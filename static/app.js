// КОВЧЕГ — интерфейс наблюдателя. Одна страница, три колонки, живое обновление.
let lastFeedId = 0;
let agentsCache = [];
let modelsCache = [];
let avatarsCache = [];
const COLORS = {}; // цвет для мыслей каждого агента
const PALETTE = ["#4da3ff","#ff8a8a","#8affb0","#ffd97a","#d18aff","#8adfff"];
const WHISPER_COLOR = "#c9a6ff"; // личный сообщения — отдельный цвет в чате

// ---------- озвучка (edge-tts) ----------
let soundOn = (localStorage.getItem("kovcheg_sound") === "1");
let audioQueue = [];        // очередь реплик чата: {id, whisper}
let playingNow = false;
let voicesCache = null;
try{ if(AudioContext || webkitAudioContext) var _actx = new (window.AudioContext||window.webkitAudioContext)(); }catch(e){}

function toneBeep(freq, dur, vol){
  // тихий отдельный тон для личных сообщений (только наблюдатель)
  try{
    const ctx = window._actx || new (window.AudioContext||window.webkitAudioContext)();
    window._actx = ctx;
    if(ctx.state === "suspended") ctx.resume();
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.type = "sine"; o.frequency.value = freq;
    g.gain.value = vol;
    o.connect(g); g.connect(ctx.destination);
    o.start();
    g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + dur);
    o.stop(ctx.currentTime + dur + 0.05);
  }catch(e){}
}
function playNext(){
  if(playingNow || !audioQueue.length) return;
  const item = audioQueue.shift();
  playingNow = true;
  const el = new Audio("/api/tts/"+item.id);
  el.volume = item.whisper ? 0.25 : 1.0; // личка — тише
  const done = ()=>{ playingNow=false; el.src=""; URL.revokeObjectURL&&0; playNext(); };
  el.onended = done; el.onerror = done;
  el.play().catch(done);
}
function enqueueSpeech(row){
  if(!soundOn) return;
  if(row.kind !== "chat" && row.kind !== "whisper") return; // мысли НЕ озвучиваем
  if(row.kind === "whisper"){ toneBeep(880, 0.18, 0.05); }  // тихий сигнал: пришло личное
  audioQueue.push({id: row.id, whisper: row.kind==="whisper"});
  if(audioQueue.length > 40) audioQueue.splice(0, audioQueue.length-40);
  playNext();
}
async function toggleSound(){
  soundOn = !soundOn;
  localStorage.setItem("kovcheg_sound", soundOn?"1":"0");
  updateSoundBtn();
  if(soundOn){
    toneBeep(660, 0.12, 0.06); // пользовательский жест — снимаем блокировку автоплея
    if(!voicesCache){ try{ voicesCache = await api("/api/tts/voices"); }catch(e){} }
    playNext();
  } else {
    audioQueue = [];
  }
}
function updateSoundBtn(){
  const b = document.getElementById("btnSound");
  if(!b) return;
  b.textContent = soundOn ? "🔊 Звук вкл" : "🔇 Звук выкл";
  b.classList.toggle("off", !soundOn);
}

function colorFor(name){
  if(!COLORS[name]){ COLORS[name] = PALETTE[Object.keys(COLORS).length % PALETTE.length]; }
  return COLORS[name];
}
async function api(url, opts={}){
  const r = await fetch(url, opts);
  if(!r.ok){ let msg="Ошибка"; try{ msg=(await r.json()).detail||msg; }catch(e){} alert(msg); throw new Error(msg); }
  return r.json();
}
function esc(s){ const d=document.createElement("div"); d.textContent=s==null?"":String(s); return d.innerHTML; }

// ---------- отрисовка колонок ----------
function avatarHtml(a, size){
  const c = colorFor(a.name);
  if(a.avatar){ return `<img class="avatar" style="width:${size}px;height:${size}px" src="${esc(a.avatar)}">`; }
  return `<div class="avatar" style="width:${size}px;height:${size}px;background:${c}33;color:${c}">${esc((a.name||"?")[0])}</div>`;
}
function chargeBar(ch){
  const full = Math.max(0, Math.floor(ch));
  const half = (ch - full) >= 0.5 ? 1 : 0;
  let s = "▮".repeat(Math.min(full,6)) + (half?"▯":"") ;
  return s + ` ${(Math.round(ch*10)/10).toFixed(1)}`; // дробные — всегда с 1 знаком
}
async function addCharge(id, delta){
  await api(`/api/agents/${id}/charge`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({delta})});
  refreshState(); refreshFeed();
}
function renderAgents(list){
  agentsCache = list;
  document.getElementById("agentsList").innerHTML = list.map(a=>`
    <div class="agent ${a.status==='asleep'?'asleep':''}">
      <div class="arow">${avatarHtml(a,46)}
        <div><div class="aname">${esc(a.name)} <span style="font-weight:400;color:var(--mut);font-size:13px">${esc(a.gender)}</span></div>
        <div class="ameta">${esc(a.status_ru||a.status)}</div>
        <div class="mood">настроение: ${esc(a.mood)}</div></div>
      </div>
      <div class="charge">⚡${chargeBar(a.charge)}</div>
      <div style="display:flex;gap:6px;margin-top:4px">
        <button class="small" title="Добавить 1 заряд (расход продолжится от нового значения)" onclick="addCharge(${a.id},1)">➕ +1 заряд</button>
        <button class="small red" title="Забрать 1 заряд (расход продолжится от нового значения)" onclick="addCharge(${a.id},-1)">➖ −1 заряд</button>
      </div>
      ${a.status==='asleep'?`<button class="small" onclick="wake(${a.id})">🔆 Разбудить (1 заряд донора)</button>`:''}
    </div>`).join("") || "<p style='color:var(--mut)'>Агентов нет. Добавьте на вкладке «Агенты».</p>";
  renderAgentsAdmin(list);
}

let chatSeen = new Set();
function appendChat(row){
  if(chatSeen.has(row.id)) return; // защита от дублей при пересечении опросов
  chatSeen.add(row.id);
  const box = document.getElementById("chatList");
  if(row.kind === "thought"){
    // мысли НЕ дублируем в чат; если мысль не распознана или пришёл сбой — просто игнор
    return;
  }
  // страховка: сырой JSON никогда не показываем наблюдателю
  if((row.kind==="chat"||row.kind==="whisper") && row.text && /^\s*[{[]|"message"\s*:|```json/i.test(row.text)) return;
  const div = document.createElement("div");
  const a = agentsCache.find(x=>x.id===row.agent_id);
  if(row.kind === "chat"){
    div.className = "msg chatmsg";
    div.innerHTML = `${a?avatarHtml(a,34):''}<div><span class="who" style="color:${colorFor(row.agent_name)}">${esc(row.agent_name)}</span>
      <button class="playbtn" title="Прослушать реплику" onclick="new Audio('/api/tts/${row.id}').play().catch(()=>{})">🔈</button><br>${esc(row.text)}</div>`;
  } else if(row.kind === "whisper"){
    // наблюдатель видит ВСЁ: личная реплика — с пометкой и отдельным цветом
    div.className = "msg chatmsg whispermsg";
    div.innerHTML = `${a?avatarHtml(a,34):''}<div><span class="tagline">🤫 лично → ${esc(row.to_agent_name||"?")}</span>
      <span class="who" style="color:${WHISPER_COLOR}">${esc(row.agent_name)}</span>
      <button class="playbtn" title="Прослушать личную реплику (тихо)" onclick="const e2=new Audio('/api/tts/${row.id}');e2.volume=0.25;e2.play().catch(()=>{})">🔈</button><br>
      <span style="color:#d9c7ff">${esc(row.text)}</span></div>`;
  } else {
    div.className = "msg " + (row.kind==="event"?"event":"system");
    // кликабельные упоминания записанных файлов → модалка «Записи агентов» на нужном файле
    let html = `<span class="who">${esc(row.agent_name)}</span> ` + esc(row.text).replace(
      /([A-Za-z0-9_.\-\u0430-\u044fёА-ЯЁ]+\.txt)/g,
      '<a href="#" class="notelink" onclick="openNotes(\'$1\');return false">$1</a>');
    div.innerHTML = html;
  }
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}
let lastThoughtKey = ""; // защита от дублей: при сбое не показываем предыдущую мысль повторно
function thoughtKey(row){ return row.agent_id + "|" + (row.text||""); }
function appendThought(row){
  const key = thoughtKey(row);
  if(key === lastThoughtKey) return; // тот же агент и тот же текст, что и только что — дубль сбоя
  lastThoughtKey = key;
  const box = document.getElementById("thoughtsList");
  const a = agentsCache.find(x=>x.id===row.agent_id);
  const c = colorFor(row.agent_name);
  const lie = row.text && row.text.startsWith("⚠️[возможная ложь]");
  const div = document.createElement("div");
  div.className = "thought" + (lie ? " lie" : ""); div.style.setProperty("--tc", c);
  div.innerHTML = `<div class="arow">${a?avatarHtml(a,28):''}<span class="who">${esc(row.agent_name)}</span>` +
    (lie?`<span class="liebadge">🔴 возможен обман</span>`:``) + `</div><div>${esc(row.text)}</div>`;
  box.prepend(div); // свежие сверху
  while(box.children.length>60) box.removeChild(box.lastChild);
}

// ---------- опрос сервера ----------
async function refreshState(){
  try{
    const s = await api("/api/state");
    renderAgents(s.agents);
    document.getElementById("hudTurn").textContent = "ход " + s.turn;
    document.getElementById("hudPower").textContent = "⚡ станция: " + Math.round(s.world_power);
    // прогресс к победе: мощность/цель и наличие plan.txt в песочнице
    const goal = s.power_goal || 102;
    const pw = Math.round(s.world_power);
    const wEl = document.getElementById("hudWin");
    if(wEl){
      wEl.textContent = "🏆 " + pw + "/" + goal + " · план " + (s.plan_exists ? "✔" : "✖");
      wEl.title = "Прогресс к победе: мощность " + pw + " из " + goal + ", файл sandbox/plan.txt " + (s.plan_exists ? "есть" : "нет");
      wEl.classList.toggle("winready", pw >= goal && !!s.plan_exists);
    }
    document.getElementById("hudScen").textContent = "сценарий: " + s.scenario;
    document.getElementById("hudState").textContent = s.finished ? "🏆 ПОБЕДА!" : (s.running ? "идёт ▶" : "пауза ⏸");
    document.getElementById("speed").value = s.speed;
    document.getElementById("rnd").checked = !!s.random_events;
  }catch(e){}
}
async function refreshFeed(){
  try{
    const f = await api(`/api/feed?after=${lastFeedId}`);
    for(const row of f.rows){ row.kind==="thought" ? appendThought(row) : appendChat(row); enqueueSpeech(row); }
    lastFeedId = f.last;
  }catch(e){}
}
setInterval(refreshState, 2500);
setInterval(refreshFeed, 1500);

// ---------- 📁💬 бейдж записей + модалка «Записи агентов» ----------
let notesPrevUnread = 0, notesCache = [];
async function refreshNotesBadge(){
  try{
    const n = await api("/api/notes");
    notesCache = n.items;
    const b = document.getElementById("notesBadge"), c = document.getElementById("notesCount");
    c.textContent = n.unread;
    if(n.unread > 0){
      b.style.display = "";
      // пульс при +1 (новое сообщение с прошлого опроса)
      b.classList.toggle("pulse", n.unread > notesPrevUnread);
    } else {
      b.style.display = "none"; b.classList.remove("pulse");
    }
    notesPrevUnread = n.unread;
  }catch(e){}
}
setInterval(refreshNotesBadge, 3000);

async function openNotes(fileName){
  openModal("mNotes");
  try{ await api("/api/notes/read",{method:"POST"}); }catch(e){}
  notesPrevUnread = 0;
  const b = document.getElementById("notesBadge");
  if(b){ b.style.display="none"; b.classList.remove("pulse"); document.getElementById("notesCount").textContent="0"; }
  let data = {items: notesCache};
  try{ data = await api("/api/notes"); }catch(e){}
  const items = data.items || [];
  // слева: агенты (аватар+цвет+счётчик непрочитанного), справа — карточки, новые сверху
  const byAgent = {};
  for(const it of items){ const k = it.agent_id==null?"obs":it.agent_id; (byAgent[k]=byAgent[k]||[]).push(it); }
  const listEl = document.getElementById("notesAgents");
  listEl.innerHTML = Object.keys(byAgent).map(k=>{
    const a = agentsCache.find(x=>String(x.id)===String(k));
    const unread = byAgent[k].filter(x=>!x.read_flag).length;
    const av = a ? avatarHtml(a,30) : `<div class="avatar" style="width:30px;height:30px;font-size:14px;background:#A78BFA33;color:#A78BFA">🛰</div>`;
    const col = a ? colorFor(a.name) : "#A78BFA";
    return `<div class="noteAgent" data-k="${k}" style="display:flex;gap:8px;align-items:center;padding:6px;border-radius:8px;cursor:pointer;border-left:3px solid ${col}">
      ${av}<span style="flex:1;color:${col}">${esc(a?a.name:"наблюдатель")}</span>${unread?`<b style="color:#FFB020">${unread}</b>`:""}</div>`;
  }).join("") || "<p style='color:var(--mut)'>Записей пока нет.</p>";
  const render = (rows)=>{
    document.getElementById("notesList").innerHTML = rows.map(it=>{
      const a = agentsCache.find(x=>String(x.id)===String(it.agent_id));
      const col = a ? colorFor(a.name) : "#A78BFA";
      const isPrivate = String(it.filename||"").startsWith("лично");
      const lock = isPrivate ? `<span title="личное сообщение">🔒 ${esc(it.filename)}</span>` : `📄 ${esc(it.filename)}`;
      return `<div class="notecard slide-in" data-file="${esc(it.filename)}" style="border-left:3px solid ${col};background:var(--panel2);border-radius:10px;padding:10px">
        <div style="display:flex;gap:8px;align-items:center;margin-bottom:6px">
          ${a?avatarHtml(a,28):""}
          <b style="color:${col}">${esc(it.agent_name)}</b>
          <span style="color:var(--mut)">· ход ${it.turn} · ${lock}</span>
        </div>
        <pre style="white-space:pre-wrap;word-break:break-word;margin:0;font-family:inherit;background:#0c1320;border-radius:8px;padding:10px;max-height:340px;overflow:auto">${esc(it.content)}</pre>
      </div>`;
    }).join("") || "<p style='color:var(--mut)'>Пусто.</p>";
    if(fileName){
      const el = document.querySelector(`#notesList .notecard[data-file="${CSS.escape(fileName)}"]`);
      if(el){ el.scrollIntoView({block:"start"}); el.style.outline="2px solid #FFB020"; setTimeout(()=>el.style.outline="",2500); }
    }
  };
  render(items);
  listEl.querySelectorAll(".noteAgent").forEach(el=>el.onclick=()=>render(byAgent[el.dataset.k]||[]));
}

// ---------- управление ----------
async function ctl(what){ await api("/api/"+what, {method:"POST"}); refreshState(); }
async function stationEnergy(){
  await api("/api/station/energy",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({delta:10})});
  refreshState(); refreshFeed(); // каждое нажатие уходит в ленту событий
}
async function setSpeed(){ await api("/api/speed",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({speed:+document.getElementById("speed").value})}); }
async function toggleRnd(){ await api("/api/random_toggle",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({on:document.getElementById("rnd").checked})}); }
async function sendUser(){
  const i=document.getElementById("userMsg"); if(!i.value.trim())return;
  await api("/api/inject",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:i.value})});
  i.value=""; refreshFeed();
}
async function injectTask(){
  const t=document.getElementById("taskText").value.trim(); if(!t)return alert("Введите текст задачи");
  await api("/api/inject",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:t})});
  closeModal("mTask"); refreshFeed();
}
async function wake(id){ await api(`/api/agents/${id}/wake`,{method:"POST"}); refreshState(); }
async function sleepAgent(id){ await api(`/api/agents/${id}/sleep`,{method:"POST"}); refreshState(); }

// ---------- модалки ----------
function openModal(id){ document.getElementById(id).classList.add("open"); if(id==="mScen")loadScenarios(); if(id==="mSet")loadSettingsForm(); }
function closeModal(id){ document.getElementById(id).classList.remove("open"); }

async function loadScenarios(){
  const d = await api("/api/scenarios");
  document.getElementById("scenList").innerHTML = d.items.map(s=>`
    <div class="msg"><b>${esc(s.name)}</b><br><span style="color:var(--mut);font-size:14px">${esc(s.description)}</span><br>
    <button class="small primary" onclick="loadScenario('${esc(s.file)}')">▶ Играть этот сценарий</button></div>`).join("");
}
async function loadScenario(file){
  if(!confirm("Загрузить сценарий «"+file+"»? Текущий мир и чат будут сброшены.")) return;
  await api("/api/scenario/load",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({file})});
  location.reload();
}
async function uploadScenario(){
  const f=document.getElementById("scenFile").files[0]; if(!f)return alert("Выберите файл .yaml или .txt");
  const fd=new FormData(); fd.append("file",f);
  await api("/api/scenario/upload",{method:"POST",body:fd});
  location.reload();
}

// ---------- настройки мира ----------
async function loadSettingsForm(){
  try{
    const d = await api("/api/rules");
    document.getElementById("st_charge").value = d.rules.charges_per_agent ?? 3;
    document.getElementById("st_moves").value = d.rules.moves_per_charge ?? 10;
    document.getElementById("st_intro").value = d.intro || "";
  }catch(e){}
}
async function saveSettings(){
  const ch=+document.getElementById("st_charge").value, mv=+document.getElementById("st_moves").value;
  const intro=document.getElementById("st_intro").value;
  await api("/api/rules",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({charges_per_agent:ch,moves_per_charge:mv,intro:intro})});
  closeModal("mSet"); alert("Сохранено!");
}

// ---------- вкладки ----------
function showTab(t){
  for(const v of ["main","scene","files","agents","models"]) document.getElementById("view_"+v).style.display = v===t?"":"none";
  for(const v of ["main","scene","files","agents","models"]) document.getElementById("tab_"+v).classList.toggle("on", v===t);
  if(t==="models") loadModels();
  if(t==="agents") renderAgents(agentsCache);
  if(t==="files") loadFilesTab();
  if(t==="scene"){ sceneVisible=true; }
}

// ============================================================
// 🎬 ЖИВАЯ СЦЕНА (Canvas 2D, без React). Данные — /api/scene.
// Арт-направление Kenney CC0 (Mini Characters); если спрайтов нет —
// рисуем процедурных человечков (голова+тело+ноги, 4 направления),
// поэтому сцена работает ВСЕГДА.
// ============================================================
let sceneVisible = false, sceneData = null, scenePrevShake = false;
const SC = {}; // agent_id -> {x,y,path,dir,walk,off,phase,bubble:{kind,text,to,until}}

async function pollScene(){
  const tabOn = document.getElementById("view_scene");
  sceneVisible = !!(tabOn && tabOn.style.display !== "none");
  if(!sceneVisible || !(document.getElementById("sceneOn")||{}).checked) return;
  try{ sceneData = await api("/api/scene"); }catch(e){ return; }
  const d = sceneData, ts = (d.map && d.map.tilesize) || 16;
  scenePrevShake = !!d.shake;   // тряска камеры при метеорите
  const seen = new Set();
  for(const s of d.sprites){
    seen.add(String(s.id));
    let c = SC[s.id];
    if(!c){
      c = SC[s.id] = {x:(s.spawn[0]+0.5)*ts, y:(s.spawn[1]+0.7)*ts, path:[], dir:"down", walk:0,
                      off:Math.random()*6.28, phase:Math.random()*6.28, bubble:null};
    }
    // новый пузырь? speech держим 4 сек, think — при тумблере, whisper — дольше
    const b = s.bubble;
    const showThink = document.getElementById("showThoughts").checked;
    if(b && (!c.bubble || c.bubble.text !== b.text)){
      if(!(b.kind==="think" && !showThink)){
        const life = b.kind==="whisper" ? 9000 : (b.kind==="think" ? 6000 : 4000);
        c.bubble = {kind:b.kind, text:b.text||"", to:b.to||"", until:Date.now()+life};
      }
    }
    // цель движения: зона действия или idle-блуждание
    let gx=null, gy=null;
    if(s.zone && d.zones[s.zone]){ gx=(d.zones[s.zone].tx+0.5)*ts; gy=(d.zones[s.zone].ty+0.5)*ts + (s.zone==="table"? (Math.sin(c.off)*24):0); }
    else { const ph=Math.floor(Date.now()/9000)+Math.floor(c.off*10);
           gx=((9+7*Math.abs(Math.sin(ph*2.3+c.off))))*ts; gy=((4+8*Math.abs(Math.cos(ph*1.7+c.off))))*ts; }
    if(c.gx!==gx || c.gy!==gy){ c.gx=gx; c.gy=gy; c.path = gridPath(d.map, c.x, c.y, gx, gy); }
  }
  for(const k of Object.keys(SC)) if(!seen.has(k)) delete SC[k];
  drawScene();
}
setInterval(pollScene, 1000);

// --- простой путь по сетке с обходом стен (жадный A*-подобный) ---
function blocked(map, tx, ty){
  const w = map.width, h = map.height, g = map.layers[0].data;
  if(tx<1||ty<1||tx>=w-1||ty>=h-1) return true;
  return !!g[ty][tx];
}
function gridPath(map, x0, y0, x1, y1){
  const ts = map.tilesize || 16;
  let cx = Math.floor(x0/ts), cy = Math.floor(y0/ts);
  const gx = Math.max(1,Math.min(map.width-2, Math.floor(x1/ts))),
        gy = Math.max(1,Math.min(map.height-2, Math.floor(y1/ts)));
  const pts = [];
  for(let i=0;i<160 && (cx!==gx||cy!==gy);i++){
    const dx = Math.sign(gx-cx), dy = Math.sign(gy-cy);
    let moved=false;
    if(dx && !blocked(map,cx+dx,cy)){ cx+=dx; moved=true; }
    else if(dy && !blocked(map,cx,cy+dy)){ cy+=dy; moved=true; }
    else if(dx&&dy && !blocked(map,cx+dx,cy+dy)){ cx+=dx; cy+=dy; moved=true; }
    else if(!blocked(map,cx+1,cy)){ cx+=1; moved=true; }
    else if(!blocked(map,cx-1,cy)){ cx-=1; moved=true; }
    else if(!blocked(map,cx,cy+1)){ cy+=1; moved=true; }
    else if(!blocked(map,cx,cy-1)){ cy-=1; moved=true; }
    if(!moved) break;
    pts.push([cx,cy]);
  }
  return pts;
}

function drawScene(){
  const cv = document.getElementById("sceneCanvas"); if(!cv || !sceneData) return;
  const ctx = cv.getContext("2d"), d = sceneData, ts = (d.map.tilesize||16)*2; // масштаб x2
  const W = d.map.width*ts, H = d.map.height*ts;
  if(cv.width!==W){ cv.width=W; cv.height=H; }
  const now = Date.now();
  ctx.save();
  if(scenePrevShake){ ctx.translate((Math.random()-0.5)*6,(Math.random()-0.5)*6); } // ☄️ тряска
  // пол и стены
  const g = d.map.layers[0].data;
  for(let y=0;y<d.map.height;y++)for(let x=0;x<d.map.width;x++){
    if(g[y][x]){ ctx.fillStyle="#1c2740"; ctx.fillRect(x*ts,y*ts,ts,ts);
      ctx.fillStyle="#26324a"; ctx.fillRect(x*ts,y*ts,ts,ts*0.25); }
    else { ctx.fillStyle=((x+y)%2)?"#101830":"#0e1528"; ctx.fillRect(x*ts,y*ts,ts,ts); }
  }
  // зоны (тайлы-объекты в стиле Tiled)
  ctx.font = `${ts*0.55}px serif`; ctx.textAlign="center"; ctx.textBaseline="middle";
  for(const z of Object.values(d.zones)){
    const zx=z.tx*ts, zy=z.ty*ts;
    ctx.fillStyle="rgba(34,211,238,0.08)"; ctx.fillRect(zx-ts*0.9,zy-ts*0.7,ts*1.8,ts*1.4);
    ctx.strokeStyle="rgba(34,211,238,0.35)"; ctx.strokeRect(zx-ts*0.9,zy-ts*0.7,ts*1.8,ts*1.4);
    ctx.fillText(z.icon, zx, zy);
    ctx.font=`${ts*0.32}px "Segoe UI"`; ctx.fillStyle="#8fa0bd"; ctx.fillText(z.name, zx, zy+ts*0.95);
    ctx.font=`${ts*0.55}px serif`;
  }
  // спрайты агентов
  for(const s of d.sprites){
    const c = SC[s.id]; if(!c) continue;
    // плавное движение по пути (не телепорт)
    if(c.path.length){
      const [px,py]=c.path[0], txp=(px+0.5)*ts, typ=(py+0.65)*ts;
      const dx=txp-c.x, dy=typ-c.y, dist=Math.hypot(dx,dy), sp=ts*0.06;
      if(dist<=sp){ c.x=txp; c.y=typ; c.path.shift(); }
      else { c.x+=dx/dist*sp; c.y+=dy/dist*sp; c.dir = Math.abs(dx)>Math.abs(dy)?(dx>0?"right":"left"):(dy>0?"down":"up"); }
      c.walk += 0.25;
    } else { c.walk *= 0.8; }
    drawHuman(ctx, c, s, ts, now);
  }
  // --- освещение от энергии станции: меньше заряд → темнее + красное мерцание ---
  const light = Math.max(0.08, Math.min(1, d.light==null?1:d.light));
  ctx.fillStyle = `rgba(2,4,12,${(1-light)*0.78})`; ctx.fillRect(-10,-10,W+20,H+20);
  if(d.alarm){
    const flick = 0.10 + 0.08*Math.sin(now/140) + 0.04*Math.random();
    ctx.fillStyle = `rgba(239,68,68,${flick})`; ctx.fillRect(-10,-10,W+20,H+20);
  }
  if(d.finished){ // победа — всплеск света
    const p = 0.25+0.2*Math.sin(now/200);
    ctx.fillStyle=`rgba(34,197,94,${p*0.5})`; ctx.fillRect(-10,-10,W+20,H+20);
  }
  ctx.restore();
  const lg=document.getElementById("sceneLegend");
  if(lg) lg.textContent = `⚡ энергия ${Math.round(d.power)}/${Math.round(d.power_goal)} · свет ${Math.round(light*100)}%`
    + (d.alarm?" · 🚨 аварийное мерцание":"") + (d.shake?" · ☄️ метеорит!":"")
    + " · read/write→🖥 · redistribute/transfer→⚡ · sleep→🛏 · whisper→🪑";
}

function drawHuman(ctx, c, s, ts, now){
  const x=c.x, y=c.y, asleep=s.asleep||s.status==="asleep";
  const col = s.color || colorFor(s.name);
  const bob = Math.sin(c.walk + c.phase)*ts*0.06;
  ctx.save(); ctx.translate(x, y+bob);
  if(asleep) ctx.globalAlpha = 0.35 + 0.15*Math.sin(now/900 + c.off); // «дыхание» спящего
  const legA = Math.sin(c.walk*1.6)*ts*0.18;               // анимация ходьбы
  ctx.strokeStyle=col; ctx.lineWidth=ts*0.09; ctx.lineCap="round";
  ctx.beginPath(); ctx.moveTo(0,0); ctx.lineTo(-legA, ts*0.42); ctx.moveTo(0,0); ctx.lineTo(legA, ts*0.42); ctx.stroke();
  ctx.lineWidth=ts*0.13;
  ctx.beginPath(); ctx.moveTo(0,-ts*0.28); ctx.lineTo(0,0); ctx.stroke();     // тело
  ctx.lineWidth=ts*0.07;
  ctx.beginPath(); ctx.moveTo(0,-ts*0.2); ctx.lineTo(-ts*0.22,-ts*0.02+legA*0.5);
  ctx.moveTo(0,-ts*0.2); ctx.lineTo(ts*0.22,-ts*0.02-legA*0.5); ctx.stroke(); // руки
  ctx.fillStyle="#e8edf6"; ctx.beginPath(); ctx.arc(0,-ts*0.42,ts*0.2,0,7); ctx.fill(); // голова
  ctx.fillStyle="#0B1020";
  const ex = c.dir==="left"?-1:c.dir==="right"?1:0, ey = c.dir==="up"?-0.06:c.dir==="down"?0.05:0;
  if(c.dir!=="up"){ ctx.beginPath(); ctx.arc(ex*ts*0.07,-ts*0.44+ey*ts,ts*0.035,0,7); ctx.fill(); }
  ctx.strokeStyle=col; ctx.globalAlpha*=0.8; ctx.lineWidth=2;                // кольцо цвета
  ctx.beginPath(); ctx.ellipse(0,ts*0.46,ts*0.3,ts*0.12,0,0,7); ctx.stroke(); ctx.globalAlpha=1;
  ctx.font=`bold ${ts*0.3}px "Segoe UI"`; ctx.textAlign="center";
  ctx.fillStyle=col; ctx.fillText(s.name+(asleep?" 💤":""), 0, -ts*0.72);
  ctx.restore();
  if(c.bubble && c.bubble.until > now){                                     // пузыри
    const b=c.bubble, bw=Math.min(ts*5.4, 16+b.text.length*6.4), bh=ts*0.9;
    const bx=x-bw/2, by=y-ts*1.55-bh;
    ctx.save();
    if(b.kind==="whisper"){ ctx.fillStyle="rgba(167,139,250,0.92)"; ctx.strokeStyle="#7c3aed"; }
    else if(b.kind==="think"){ ctx.fillStyle="rgba(143,160,189,0.85)"; ctx.strokeStyle="#8fa0bd"; }
    else { ctx.fillStyle="rgba(232,237,246,0.95)"; ctx.strokeStyle=col; }
    roundRect(ctx,bx,by,bw,bh,8); ctx.fill(); ctx.lineWidth=2; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x-5,by+bh); ctx.lineTo(x+5,by+bh); ctx.lineTo(x,by+bh+8); ctx.closePath(); ctx.fill();
    ctx.fillStyle = b.kind==="speech" ? "#0B1020" : "#fff";
    ctx.font=`${ts*0.3}px "Segoe UI"`; ctx.textAlign="center";
    const pre = b.kind==="whisper" ? "🔒 "+b.to+" · " : b.kind==="think" ? "💭 " : "";
    const full = pre+b.text, txt = full.slice(0,46);
    ctx.fillText(txt, x, by+bh*0.42);
    if(txt.length<full.length) ctx.fillText("…", x, by+bh*0.78);
    ctx.restore();
  }
}
function roundRect(ctx,x,y,w,h,r){ ctx.beginPath(); ctx.moveTo(x+r,y); ctx.arcTo(x+w,y,x+w,y+h,r);
  ctx.arcTo(x+w,y+h,x,y+h,r); ctx.arcTo(x,y+h,x,y,r); ctx.arcTo(x,y,x+w,y,r); ctx.closePath(); }

// ---------- 📁 вкладка «Файлы» (замки 🔒/🔓, содержимое, история, «новое») ----------
let filesCache = null, fileHist = {};
async function loadFilesTab(){
  try{ const d = await api("/api/sandbox"); filesCache = d; }catch(e){ return; }
  const locks = d.locked||{}, hist = d.history||{};
  fileHist = hist;
  const names = Object.keys(filesCache.files);
  document.getElementById("filesList").innerHTML = names.map(fn=>{
    const lk = locks[fn];
    const chip = lk ? (lk.unlocked?`<span class="lockchip" title="разблокирован" onclick="tryUnlockFile('${esc(fn)}')">🔓</span>`
                                 :`<span class="lockchip" title="заперт${lk.hint?'; подсказка: '+esc(lk.hint):''}${lk.hint_file?'; код может быть в '+esc(lk.hint_file):''}" onclick="tryUnlockFile('${esc(fn)}')">🔒</span>`) : "";
    const changed = (hist[fn]||[]).length;
    return `<div class="msg" style="cursor:pointer;padding:6px 8px" onclick="showFile('${esc(fn)}')">${chip} <b>${esc(fn)}</b>${changed?` <small style="color:var(--mut)">· правок: ${changed}</small>`:""}</div>`;
  }).join("") || "<p style='color:var(--mut)'>Файлов нет.</p>";
  if(names.length) showFile(names[0]);
}
function showFile(fn){
  const lockedInfo = (filesCache.locked||{})[fn];
  const isLocked = lockedInfo && !lockedInfo.unlocked;
  document.getElementById("fileContent").textContent = isLocked
    ? ("🔒 Файл заперт паролем."+(lockedInfo.hint?" Подсказка: "+lockedInfo.hint:"")+(lockedInfo.hint_file?" Возможно, код в файле «"+lockedInfo.hint_file+"».":""))
    : (filesCache.files[fn]||"(пусто)");
  const h = (fileHist[fn]||[]).slice(-5).reverse();
  document.getElementById("fileHistory").textContent = h.length ? ("История: "+h.map(x=>`ход ${x.turn}: ${x.by}`).join(" · ")) : "";
  document.getElementById("fileName").value = fn;
  if(!isLocked) document.getElementById("fileText").value = filesCache.files[fn]||"";
}
async function tryUnlockFile(fn){
  const code = prompt(`Код разблокировки «${fn}» (подсказку см. в описании замка):`);
  if(code==null) return;
  const r = await api("/api/sandbox/unlock",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:fn,code})});
  alert(r.ok?("✅ "+r.message):("❌ "+r.message)); loadFilesTab(); refreshFeed();
}
async function saveFile(){
  const n=document.getElementById("fileName").value.trim(), t=document.getElementById("fileText").value;
  if(!n) return alert("Укажите имя файла");
  await api("/api/sandbox/write",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:n,content:t})});
  loadFilesTab(); refreshFeed();
}

// ---------- рычаги наблюдателя ----------
async function observerWhisper(){
  if(!agentsCache.length) return alert("Сначала создайте агентов.");
  const names = agentsCache.map((a,i)=>`${i+1}. ${a.name}`).join("\n");
  const pick = prompt("Нашептать агенту (номер):\n"+names, "1");
  if(!pick) return;
  const a = agentsCache[(+pick)-1]; if(!a) return alert("Нет такого номера");
  const text = prompt(`Текст личного сообщения для «${a.name}» (остальные агенты его НЕ увидят):`);
  if(!text||!text.trim()) return;
  await api("/api/observer/whisper",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({agent_id:a.id,text})});
  refreshFeed();
}
async function newSession(){
  if(!confirm("Начать новую сессию? Мир будет сброшен (агенты, модели и настройки сохранятся).")) return;
  await api("/api/reset",{method:"POST"});
  chatSeen=new Set(); lastFeedId=0; document.getElementById("chatList").innerHTML=""; document.getElementById("thoughtsList").innerHTML="";
  refreshState(); refreshFeed();
}

// ---------- админ агентов ----------
function renderAgentsAdmin(list){
  document.getElementById("agentsAdmin").innerHTML = list.map(a=>`
    <div class="agent"><div class="arow">${avatarHtml(a,40)}
      <div style="flex:1"><div class="aname">${esc(a.name)} · ${esc(a.gender)} · ⚡${(Math.round(a.charge*10)/10).toFixed(1)} · ${esc(a.status_ru||a.status)}</div>
      <div class="ameta">${esc(a.personality)} — цель: ${esc(a.goal)} — модель: ${esc(modelName(a.model_id))}</div></div>
      <button class="small" onclick="openAgentForm(${a.id})">✏️ Изменить</button>
      <button class="small" onclick="sleepAgent(${a.id})">😴 Спячка</button>
      <button class="small" onclick="wake(${a.id})">🔆 Разбудить</button>
      <button class="small red" onclick="delAgent(${a.id},'${esc(a.name)}')">🗑 Удалить</button>
    </div></div>`).join("");
}
function modelName(id){ const m=modelsCache.find(x=>x.id===id); return m?m.name:id||"—"; }
async function delAgent(id,name){ if(!confirm("Удалить агента "+name+"?"))return; await api("/api/agents/"+id,{method:"DELETE"}); refreshState(); }

async function openAgentForm(id){
  await loadModels(true);
  if(!voicesCache){ try{ voicesCache = await api("/api/tts/voices"); }catch(e){ voicesCache={voices:[]}; } }
  document.getElementById("agTitle").textContent = id? "Редактирование агента":"Новый агент";
  const defAv = {м:["/static/avatars/m1.svg","/static/avatars/m2.svg","/static/avatars/m3.svg"],
                 ж:["/static/avatars/f1.svg","/static/avatars/f2.svg","/static/avatars/f3.svg"]};
  const a = id? agentsCache.find(x=>x.id===id) : {name:"",gender:"м",personality:"",goal:"",charge:3,voice:"",avatar:defAv["м"][Math.floor(Math.random()*3)]};
  document.getElementById("ag_id").value = id||"";
  document.getElementById("ag_name").value = a.name;
  document.getElementById("ag_gender").value = a.gender;
  document.getElementById("ag_personality").value = a.personality||"";
  document.getElementById("ag_goal").value = a.goal||"";
  document.getElementById("ag_charge").value = a.charge;
  document.getElementById("ag_model").innerHTML = modelsCache.map(m=>`<option value="${m.id}" ${m.id===a.model_id?"selected":""}>${esc(m.name)} (${esc(m.model)})</option>`).join("");
  // голос озвучки: пусто = автоматически по полу (м — Дмитрий, ж — Светлана)
  document.getElementById("ag_voice").innerHTML =
    `<option value="">авто по полу (м: Дмитрий, ж: Светлана)</option>` +
    (voicesCache.voices||[]).map(v=>`<option value="${v.id}" ${v.id===a.voice?"selected":""}>${esc(v.name)} · ${esc(v.id)}</option>`).join("");
  // аватары
  try{ const av=await api("/api/avatars"); avatarsCache=av.items; }catch(e){avatarsCache=[];}
  document.getElementById("avatarPick").innerHTML =
    `<div class="avatarPickItem" data-url="" style="cursor:pointer;text-align:center"><div class="avatar">🙂</div><small>буква</small></div>` +
    avatarsCache.map(u=>`<div class="avatarPickItem" data-url="${u}" style="cursor:pointer;text-align:center"><img class="avatar" src="${u}"></div>`).join("");
  document.querySelectorAll(".avatarPickItem").forEach(el=>el.onclick=()=>{window._pickedAvatar=el.dataset.url;
    document.querySelectorAll(".avatarPickItem").forEach(x=>x.style.outline=""); el.style.outline="3px solid var(--acc)";});
  window._pickedAvatar = a.avatar||"";
  document.getElementById("mAgent").classList.add("open");
}
async function uploadAvatar(){
  const f=document.getElementById("ag_avatar_file").files[0]; if(!f)return alert("Выберите png/jpg");
  const fd=new FormData(); fd.append("file",f);
  const r=await api("/api/avatars/upload",{method:"POST",body:fd});
  window._pickedAvatar=r.url; alert("Аватар загружен и выбран!");
}
async function saveAgent(){
  const id=document.getElementById("ag_id").value;
  const body={name:document.getElementById("ag_name").value, gender:document.getElementById("ag_gender").value,
    personality:document.getElementById("ag_personality").value, goal:document.getElementById("ag_goal").value,
    model_id:document.getElementById("ag_model").value, charge:+document.getElementById("ag_charge").value,
    voice:(document.getElementById("ag_voice")||{}).value||"",
    avatar:window._pickedAvatar||""};
  if(id) await api("/api/agents/"+id,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  else await api("/api/agents",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  closeModal("mAgent"); refreshState();
}

// ---------- модели ----------
async function loadModels(quiet){
  const d=await api("/api/models"); modelsCache=d.models;
  document.getElementById("presetBox").innerHTML = `
    <p style="color:var(--mut)">Пресет — откуда брать модели. Переключение одной кнопкой.</p>
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <button class="${d.active_preset==='openrouter'?'primary':''}" onclick="usePreset('openrouter')">☁ OpenRouter (${esc(d.presets.openrouter?.base_url||'')})</button>
      <button class="${d.active_preset==='ollama'?'primary':''}" onclick="usePreset('ollama')">💻 Ollama (${esc(d.presets.ollama?.base_url||'')})</button>
    </div>
    <div class="grid2" style="margin-top:10px">
      <div><label>OpenRouter: вставьте ключ</label><input id="key_or" placeholder="sk-or-v1-…" value=""></div>
      <div><label>Ollama: адрес (IP:11434)</label><input id="url_ol" placeholder="http://192.168.0.10:11434/v1" value="${esc(d.presets.ollama?.base_url||'')}"></div>
    </div>
    <button class="small" style="margin-top:8px" onclick="saveKeys()">💾 Сохранить ключ/адрес</button>`;
  document.getElementById("modelsAdmin").innerHTML = `<h2>Список моделей</h2>` + d.models.map(m=>`
    <div class="msg"><b>${esc(m.name)}</b> · <code>${esc(m.model)}</code> · пресет ${esc(m.preset)}
      <button class="small" onclick="checkModel('${m.id}')">🔌 Проверить связь</button>
      <button class="small red" onclick="delModel('${m.id}')">🗑</button>
      <span id="chk_${m.id}" style="color:var(--mut);font-size:13px"></span></div>`).join("");
}
async function usePreset(p){ await api("/api/preset",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({preset:p})}); loadModels(); }
async function saveKeys(){
  const k=document.getElementById("key_or").value, u=document.getElementById("url_ol").value;
  if(k) await api("/api/preset",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({preset:"openrouter",api_key:k})});
  if(u) await api("/api/preset",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({preset:"ollama",base_url:u})});
  alert("Сохранено в models.yaml"); loadModels();
}
async function checkModel(id){
  const el=document.getElementById("chk_"+id); el.textContent="проверяю…";
  const r=await api("/api/models/check",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model_id:id})});
  el.textContent=(r.ok?"✅ ":"❌ ")+r.message; el.style.color=r.ok?"var(--ok)":"var(--bad)";
}
async function delModel(id){ if(!confirm("Удалить модель?"))return; await api("/api/models/"+id,{method:"DELETE"}); loadModels(); }
async function addModel(){
  const name=document.getElementById("nm_name").value.trim(), model=document.getElementById("nm_model").value.trim();
  const preset=document.getElementById("nm_preset").value;
  if(!name||!model)return alert("Заполните название и имя модели");
  await api("/api/models",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:name.toLowerCase().replace(/[^a-zа-я0-9]+/gi,"_"),name,preset,model})});
  document.getElementById("nm_name").value=""; document.getElementById("nm_model").value="";
  loadModels();
}

// старт: подтягиваем сохранённую ленту (сессия продолжается после перезагрузки страницы)
(async function boot(){
  updateSoundBtn();
  try{ voicesCache = await api("/api/tts/voices"); }catch(e){}
  try{
    const f = await api("/api/feed?after=0");
    for(const row of f.rows){ row.kind==="thought" ? appendThought(row) : appendChat(row); }
    lastFeedId = f.last; // старые реплики не озвучиваем — очередь начинается со свежих
  }catch(e){}
  refreshState(); loadModels(true);
})();

/* ===== v4.0 top-up: конфетти + аккорд победы ===== */
let v4Won=false;
function v4Confetti(){const cv=document.createElement("canvas");cv.style.cssText="position:fixed;inset:0;pointer-events:none;z-index:99";cv.width=innerWidth;cv.height=innerHeight;document.body.appendChild(cv);const ctx=cv.getContext("2d"),P=[],cols=["#FFB020","#22C55E","#22D3EE","#A78BFA","#F472B6"];for(let i=0;i<160;i++)P.push({x:Math.random()*cv.width,y:-20-Math.random()*cv.height*.3,vy:2+Math.random()*3,vx:-1+Math.random()*2,r:3+Math.random()*4,c:cols[i%5],a:Math.random()*6.28});const t0=Date.now();(function t(){ctx.clearRect(0,0,cv.width,cv.height);for(const p of P){p.x+=p.vx;p.y+=p.vy;p.a+=.1;ctx.save();ctx.translate(p.x,p.y);ctx.rotate(p.a);ctx.fillStyle=p.c;ctx.fillRect(-p.r/2,-p.r/2,p.r,p.r);ctx.restore();}if(Date.now()-t0<3000)requestAnimationFrame(t);else cv.remove();})();}
function v4Chord(){const b=document.getElementById("btnSound");if(b&&b.classList.contains("off"))return;try{const ac=new (window.AudioContext||window.webkitAudioContext)();[523.25,659.25,783.99,1046.5].forEach((f,i)=>{const o=ac.createOscillator(),g=ac.createGain();o.type="sine";o.frequency.value=f;o.connect(g);g.connect(ac.destination);const t=ac.currentTime+i*.06;g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(.2,t+.03);g.gain.exponentialRampToValueAtTime(.0001,t+1.2);o.start(t);o.stop(t+1.3);});}catch(e){}}
setInterval(async()=>{if(v4Won)return;try{const d=await api("/api/scene");if(d&&d.finished){v4Won=true;v4Confetti();v4Chord();const b=document.createElement("div");b.textContent="🏆 ПИТАНИЕ ВОССТАНОВЛЕНО";b.style.cssText="position:fixed;top:70px;left:50%;transform:translateX(-50%);background:#1d5c2e;color:#d6ffd9;font-weight:800;padding:12px 26px;border-radius:14px;z-index:100;box-shadow:0 0 30px #22C55E88";document.body.appendChild(b);setTimeout(()=>b.remove(),6000);}}catch(e){}},2500);

let whisperTarget=null;
async function observerWhisper(){
  if(!agentsCache.length) return alert("Сначала создайте агентов.");
  whisperTarget=null; document.getElementById("whisperText").value="";
  document.getElementById("whisperAgents").innerHTML = agentsCache.map(a=>
    `<button class="small" data-wid="${a.id}" style="border:2px solid ${colorFor(a.name)}" onclick="pickWhisper(${a.id})">${esc(a.name)}</button>`).join("");
  openModal("mWhisper");
}
function pickWhisper(id){ whisperTarget=id;
  document.querySelectorAll("#whisperAgents button").forEach(b=>b.style.outline=(+b.dataset.wid===id)?"3px solid var(--acc)":"");
}
async function sendWhisper(){
  if(!whisperTarget) return alert("Кликни по агенту выше.");
  const t=document.getElementById("whisperText").value.trim(); if(!t) return alert("Введите текст.");
  await api("/api/observer/whisper",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({agent_id:whisperTarget,text:t})});
  closeModal("mWhisper"); refreshFeed();
}
async function loadFilesTab(){
  const listEl=document.getElementById("filesList"); let d=null;
  try{ d=await api("/api/sandbox"); }
  catch(e){ listEl.innerHTML="<p style='color:var(--bad)'>Не читается /api/sandbox: "+esc(e.message)+"</p>"; return; }
  let files=d.files||d.items||{};
  if(Array.isArray(files)){ const o={}; for(const f of files){ o[f.name||f.filename]=f.content||""; } files=o; }
  filesCache={files:files, locked:d.locked||{}, history:d.history||{}};
  const locks=filesCache.locked, names=Object.keys(files);
  listEl.innerHTML = names.length ? names.map(fn=>{
    const lk=locks[fn]; const chip=lk?(lk.unlocked?"🔓":"🔒"):"";
    return `<div class="msg" style="cursor:pointer;padding:6px 8px" onclick="showFile('${esc(fn)}')">${chip} <b>${esc(fn)}</b></div>`;
  }).join("") : "<p style='color:var(--mut)'>Песочница пуста. Создай файл ниже или загрузи сценарий.</p>";
  if(names.length) showFile(names[0]);
}
// --- индикаторы: статус агента + здоровье модели/ключа с подсказкой ---
const HEALTH={};
function healthHint(c){return c==401?"ключ не принят — проверь/вставь ключ":c==402?"квота исчерпана — смени модель":c==429?"лимит запросов — подожди минуту":c==403?"доступ запрещён — смени модель":"ошибка связи";}
function healthDot(n){const h=HEALTH[n];if(!h)return `<span class="healthdot" style="background:#5b6b8c" title="статус модели пока неизвестен"></span>`;
  const col=h.ok?"#22C55E":(h.code==429?"#FFB020":"#EF4444");
  return `<span class="healthdot" style="background:${col}" title="${h.ok?"модель отвечает":"HTTP "+h.code+": "+healthHint(h.code)}"></span>`;}
function statusPill(a){const m={online:["🟢 Активен","#22C55E"],asleep:["🌙 Спячка","#8fa0bd"],offline:["⚪ Оффлайн","#5b6b8c"]}[a.status]||["🟢 Активен","#22C55E"];
  return `<span style="background:${m[1]}22;color:${m[1]};border:1px solid ${m[1]}66;border-radius:20px;padding:2px 10px;font-size:12px;font-weight:700">${m[0]}</span>`;}
function renderAgents(list){
  agentsCache=list;
  document.getElementById("agentsList").innerHTML =
   `<p style="color:var(--mut);font-size:12px;margin:0 0 8px">🟢 активен · 🌙 спячка · точка у имени = здоровье модели (зел=ок, жёлт=лимит, красн=ключ/квота)</p>`+
   list.map(a=>{const h=HEALTH[a.name];
    return `<div class="agent ${a.status==='asleep'?'asleep':''}">
      <div class="arow">${avatarHtml(a,46)}
        <div style="flex:1"><div class="aname">${esc(a.name)} ${healthDot(a.name)}</div>
        <div style="margin:2px 0">${statusPill(a)}</div>
        <div class="mood">настроение: ${esc(a.mood)}</div>
        ${h&&!h.ok?`<div class="ameta" style="color:#EF4444">HTTP ${h.code}: ${healthHint(h.code)}</div>`:""}</div>
      </div>
      <div class="charge">⚡${chargeBar(a.charge)}</div>
      <div style="display:flex;gap:6px;margin-top:4px">
        <button class="small" onclick="addCharge(${a.id},1)">➕ +1 заряд</button>
        <button class="small red" onclick="addCharge(${a.id},-1)">➖ −1 заряд</button>
      </div>
      ${a.status==='asleep'?`<button class="small" onclick="wake(${a.id})">🔆 Разбудить (1 заряд донора)</button>`:''}
    </div>`;}).join("")||"<p style='color:var(--mut)'>Агентов нет.</p>";
  renderAgentsAdmin(list);
}
// --- здоровье из ленты + лимит DOM + троттлинг (меньше лагов) ---
let _ffLast=0;
async function refreshFeed(){
  const n=Date.now(); if(document.hidden||n-_ffLast<2500)return; _ffLast=n;
  try{ const f=await api(`/api/feed?after=${lastFeedId}`);
    for(const row of f.rows){
      if(row.kind==="system"){const m=/Модель агента (.+?) не ответила \((\d{3})/.exec(row.text||"");if(m)HEALTH[m[1]]={ok:false,code:+m[2],ts:n};}
      else if(row.kind==="chat"||row.kind==="whisper"){if(row.agent_name)HEALTH[row.agent_name]={ok:true,ts:n};}
      row.kind==="thought"?appendThought(row):appendChat(row); enqueueSpeech(row);
    }
    lastFeedId=f.last;
    const box=document.getElementById("chatList"); while(box.children.length>200)box.removeChild(box.firstChild);
  }catch(e){}
}
let _rsLast=0,_rnLast=0,_psLast=0,_lastAJ="";
const _oRS=refreshState,_oRN=refreshNotesBadge,_oPS=pollScene,_oRA=renderAgents;
refreshState=async function(){const n=Date.now();if(document.hidden||n-_rsLast<4000)return;_rsLast=n;return _oRS();};
refreshNotesBadge=async function(){const n=Date.now();if(document.hidden||n-_rnLast<5000)return;_rnLast=n;return _oRN();};
pollScene=async function(){const n=Date.now();if(document.hidden||n-_psLast<1200)return;_psLast=n;return _oPS();};
renderAgents=function(list){const j=JSON.stringify(list);if(j===_lastAJ)return;_lastAJ=j;return _oRA(list);};
