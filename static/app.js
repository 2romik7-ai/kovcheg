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
  for(const v of ["main","agents","models"]) document.getElementById("view_"+v).style.display = v===t?"":"none";
  for(const v of ["main","agents","models"]) document.getElementById("tab_"+v).classList.toggle("on", v===t);
  if(t==="models") loadModels();
  if(t==="agents") renderAgents(agentsCache);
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
