'use strict';
// The fragment authenticates this tab to the local process.
const session = location.hash.slice(1);
history.replaceState(null, '', '/');
const cards = [];
let intervalMs;
let maxViewing;
async function api(path, data) {
  const response = await fetch(path, {method: data ? 'POST' : 'GET', cache: 'no-store',
    headers: {'X-Narae-Session': session, ...(data ? {'Content-Type': 'application/json'} : {})},
    ...(data ? {body: JSON.stringify(data)} : {})});
  const value = await response.json();
  if (!response.ok || value.ok === false) throw new Error(value.error || '관제 요청 실패');
  return data ? value.result : value;
}
function makeCard(name) {
  const root = document.querySelector('#device-card').content.firstElementChild.cloneNode(true);
  document.querySelector('#grid').append(root);
  const $ = selector => root.querySelector(selector);
  $('h2').textContent = name;
  const img = $('img'), status = $('.status');
  const powerPanel = document.querySelector('#device-power').content.firstElementChild.cloneNode(true);
  root.append(powerPanel);
  const ai = document.querySelector('#phone-ai').content.firstElementChild.cloneNode(true);
  root.append(ai);
  let proposal = null, expiry;
  const state = {name, active: false, busy: false, timer: null, frame: null, armed: false, generation: 0,
    receivedAt: -Infinity, gesture: null, power: null};
  const request = (operation, args = {}) => api('/api/device', {device: name, operation, arguments: args});
  function message(text, error = false) { status.textContent = text; status.classList.toggle('error', error); }
  function buttons() {
    $('.start').disabled = state.busy || state.active;
    $('.arm').disabled = state.busy || state.gesture !== null || !state.active || state.armed;
    const ready = state.armed && !!state.frame;
    ai.querySelector('.ask').disabled = !ready || state.busy || !!state.gesture;
    ai.querySelector('.apply').disabled = !proposal || !ready || state.busy || !!state.gesture;
    for (const b of root.querySelectorAll('.controls button,.typing button')) b.disabled = !ready || state.busy || state.gesture !== null;
    for (const field of root.querySelectorAll('select,.typing input')) field.disabled = !ready;
    const interactive = ready && (state.frame.tap_supported || state.frame.scrollable.length > 0);
    $('.screen').classList.toggle('interactive', interactive);
    $('.screen').classList.toggle('live', interactive && !state.busy);
    $('.control-state').textContent = state.armed ? '이 기기 제어권 확인됨' : '관찰 전용';
    for (const b of powerPanel.querySelectorAll('[data-power]')) {
      const kind = b.dataset.power;
      b.disabled = state.busy || state.gesture !== null ||
        (kind !== 'status' && (!state.power?.operator_approved || !state.power.supported?.[kind]));
    }
  }
  function clearFrame() {
    state.frame = null;
    img.hidden = true; img.removeAttribute('src');
    $('.empty').hidden = false;
  }
  function halt(text, error = false) {
    clearProposal();
    state.active = state.armed = false; state.generation++;
    state.gesture = null;
    clearTimeout(state.timer); clearFrame(); message(text, error); buttons();
  }
  async function stop() {
    halt('중지됨 · 기기의 원격 모드는 유지됩니다.');
    try { await request('stop'); } catch (e) { message(e.message, true); }
  }
  function options(select, entries, placeholder) {
    const current = [...select.options].slice(1);
    if (current.length === entries.length && entries.every(([id, label], i) =>
      current[i].value === String(id) && current[i].text === label)) return;
    const chosen = select.value;
    select.replaceChildren(new Option(placeholder, ''));
    for (const [id, label] of entries) select.add(new Option(label, String(id)));
    if (chosen !== '' && [...select.options].some(o => o.value === chosen)) select.value = chosen;
    else if (entries.length === 1) select.value = String(entries[0][0]);
  }
  async function receiveFrame(generation, start = false) {
    // Leave time between Android screenshots even after a quick control action.
    const wait = Math.min(intervalMs, 1000) - (performance.now() - state.receivedAt);
    if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
    if (state.generation !== generation || !state.active || document.hidden) return;
    const frame = await request('frame', {start});
    state.receivedAt = performance.now();
    if (state.generation === generation && state.active && !document.hidden) await display(frame);
  }
  async function display(frame) {
    const generation = state.generation;
    const decoded = new Image(); decoded.src = frame.image;
    await decoded.decode();
    if (!state.active || generation !== state.generation) return;
    state.frame = frame; state.armed = frame.armed;
    img.src = frame.image; img.alt = name + ' · 방금 받은 실제 화면'; img.hidden = false;
    $('.empty').hidden = true;
    options($('.edit-target'), frame.editable.map(n => [n.id, n.label]), '입력란 선택');
    options($('.scroll-target'), frame.scrollable.map(id => [id, '스크롤 영역 ' + id]), '스크롤 영역');
    message('수신 ' + new Date(frame.captured_at * 1000).toLocaleTimeString('ko-KR') + ' · ' + frame.width + '×' + frame.height);
  }
  function schedule() {
    clearTimeout(state.timer);
    if (state.active && !state.gesture && !proposal && !document.hidden) state.timer = setTimeout(() => refresh(false), intervalMs);
  }
  async function refresh(start) {
    if (state.busy || state.gesture || document.hidden || (!start && !state.active)) return;
    if (start && !state.active && cards.filter(card => card.state.active).length >= maxViewing) {
      message('최대 ' + maxViewing + '대의 화면을 함께 볼 수 있습니다.', true);
      return;
    }
    state.active = true; state.busy = true; buttons();
    const generation = state.generation;
    try {
      await receiveFrame(generation, start);
    } catch (e) { if (generation === state.generation) halt(e.message + ' · 자동 재연결 없음', true); }
    finally { state.busy = false; buttons(); schedule(); }
  }
  async function arm() {
    if (state.busy || state.gesture || !state.active || state.armed || document.hidden) return;
    clearTimeout(state.timer); state.busy = true; buttons();
    const generation = state.generation;
    try {
      await request('arm');
      if (generation === state.generation && state.active) {
        clearFrame(); state.armed = true;
        message('제어권 확인됨 · 새 화면 수신 중…');
        await receiveFrame(generation);
      }
    } catch (e) { if (generation === state.generation) halt(e.message, true); }
    finally { state.busy = false; buttons(); schedule(); }
  }
  async function action(kind, extra = {}) {
    if (!state.armed || !state.frame || state.busy || state.gesture || !state.active || document.hidden) return;
    const generation = state.generation;
    clearTimeout(state.timer); state.busy = true; buttons();
    clearProposal();
    const frameId = state.frame.frame_id;
    // The displayed frame is consumed exactly once, including on timeout.
    state.frame = null;
    try {
      await request('action', {action: kind, frame_id: frameId, ...extra});
      if (generation === state.generation && state.active) {
        message('조작 요청 수락 · 새 화면으로 결과 확인 중…');
        // One observation; no automatic mutation retry.
        await receiveFrame(generation);
      }
    } catch (e) { if (generation === state.generation) halt(e.message + ' · 조작을 재전송하지 않았습니다.', true); }
    finally { state.busy = false; buttons(); schedule(); }
  }
  async function power(kind) {
    if (state.busy || state.gesture || document.hidden) return;
    const args = {action: kind};
    if (kind !== 'status') {
      args.reason = name + ' 기기의 ' + powerPanel.querySelector('[data-power="' + kind + '"]').textContent + '을 사용자가 요청했습니다.';
    }
    if (kind === 'keep-awake') {
      const duration = powerPanel.querySelector('input');
      if (!duration.reportValidity()) return;
      args.seconds = duration.valueAsNumber;
    }
    clearTimeout(state.timer); state.busy = true; buttons();
    const generation = state.generation;
    const output = powerPanel.querySelector('.power-status');
    output.textContent = '확인 중…';
    try {
      const result = await request('power', args);
      if (generation !== state.generation) return;
      if (kind === 'status') {
        state.power = result;
        const screen = result.locked === true ? '잠김' : result.interactive === true ? '화면 켜짐' : '화면 상태 미확인';
        const support = ['lock', 'keep-awake'].filter(key => result.supported[key]).length;
        const permission = result.operator_approved ? '' : ' · 운영자 위임 필요';
        const remaining = result.awake_remaining_seconds > 0 ? ' · 유지 ' + result.awake_remaining_seconds + '초 남음' : '';
        output.textContent = screen + permission + remaining + (support < 2 ? ' · 일부 전원 기능은 기기 앱 업데이트 필요' : '');
      } else {
        if (kind === 'lock') halt('화면 관제를 중지했습니다.');
        output.textContent = result.verified ? '기기 상태를 확인했습니다.' : '요청 응답을 받았습니다. 화면 상태에서 확인하세요.';
        if (kind === 'wake' && state.active) await receiveFrame(generation);
      }
    } catch (error) {
      if (generation !== state.generation) return;
      if (kind === 'lock') halt('화면 관제를 중지했습니다.');
      output.textContent = error.message;
    } finally {
      state.busy = false; buttons(); schedule();
    }
  }
  function clearProposal() {
    clearTimeout(expiry);
    proposal = null;
    ai.querySelector('.preview').textContent = '';
  }
  async function phoneAI(apply) {
    if (!state.active || !state.armed || !state.frame || state.busy || state.gesture || document.hidden) return;
    const text = ai.querySelector('input').value.trim();
    if ((apply && !proposal) || (!apply && !text)) return;
    const pending = proposal;
    clearProposal();
    clearTimeout(state.timer);
    state.busy = true; buttons();
    const generation = state.generation;
    message(apply ? '화면이 그대로인지 확인 중…' : '스테이션 AI가 화면을 확인 중…');
    try {
      if (apply) {
        await request('ai_apply', {id: pending.id});
        await receiveFrame(generation);
      } else {
        const offered = await request('ai_propose', {instruction: text});
        if (generation !== state.generation || document.hidden) return;
        await display(offered.frame);
        if (generation !== state.generation || !state.active || document.hidden) return;
        proposal = offered.proposal;
        ai.querySelector('.preview').textContent = proposal ? `${proposal.label} · 화면 좌표 (${proposal.x}, ${proposal.y}) · 30초 안에 확인` : '안전하게 제안할 터치가 없어요.';
        if (proposal) expiry = setTimeout(() => { clearProposal(); buttons(); schedule(); }, 30000);
      }
    } catch (e) { if (generation === state.generation) halt(e.message, true); }
    finally { state.busy = false; buttons(); schedule(); }
  }
  ai.querySelector('.ask').onclick = () => phoneAI(false);
  ai.querySelector('.apply').onclick = () => phoneAI(true);
  $('.start').onclick = () => refresh(true);
  $('.stop').onclick = stop;
  $('.arm').onclick = arm;
  $('.expand').onclick = () => { const expanded = root.classList.toggle('expanded'); $('.expand').textContent = expanded ? '격자로 복귀' : '크게 보기'; };
  function scroll(kind) {
    const id = $('.scroll-target').value;
    if (!id) { message('스크롤 영역을 선택하세요.', true); return; }
    action(kind, {node_id: Number(id)});
  }
  img.onpointerdown = e => {
    if (e.button !== 0 || !state.armed || !state.frame || state.gesture || document.hidden) return;
    if (!state.frame.tap_supported && !state.frame.scrollable.length) return;
    if (state.busy) {
      message('새 화면을 받는 중입니다. 화면이 갱신되면 다시 터치하세요.');
      return;
    }
    clearTimeout(state.timer);
    const box = img.getBoundingClientRect();
    img.setPointerCapture(e.pointerId);
    state.gesture = {id: e.pointerId, x: e.clientX, y: e.clientY, box, frame: state.frame, moved: false};
    buttons();
  };
  img.onpointermove = e => {
    const gesture = state.gesture;
    if (gesture?.id === e.pointerId && Math.hypot(e.clientX - gesture.x, e.clientY - gesture.y) >= 12) {
      gesture.moved = true;
    }
  };
  function finishGesture(e) {
    const gesture = state.gesture;
    if (!gesture || gesture.id !== e.pointerId) return null;
    state.gesture = null;
    buttons();
    schedule();
    return gesture;
  }
  img.onpointercancel = finishGesture;
  img.onlostpointercapture = finishGesture;
  img.onpointerup = e => {
    const gesture = finishGesture(e);
    if (!gesture || state.frame !== gesture.frame) return;
    const dx = e.clientX - gesture.x, dy = e.clientY - gesture.y;
    if (Math.abs(dy) >= 24 && Math.abs(dy) > Math.abs(dx)) {
      scroll(dy < 0 ? 'scroll_forward' : 'scroll_backward');
      return;
    }
    if (gesture.moved || Math.hypot(dx, dy) >= 12 || !gesture.frame.tap_supported) return;
    // The <img> element keeps its natural aspect ratio; letterbox is outside it.
    const {box} = gesture;
    const {width, height} = gesture.frame;
    const x = (gesture.x - box.left) * width / box.width;
    const y = (gesture.y - box.top) * height / box.height;
    if (x >= 0 && y >= 0 && x < width && y < height) action('tap', {x, y});
  };
  for (const b of root.querySelectorAll('[data-action]')) b.onclick = () => {
    const kind = b.dataset.action;
    if (kind.startsWith('scroll_')) scroll(kind);
    else action(kind);
  };
  $('.typing').onsubmit = e => {
    e.preventDefault(); const id = $('.edit-target').value;
    if (!id) { message('입력할 항목을 선택하세요.', true); return; }
    action('type', {node_id: Number(id), text: $('.text').value});
  };
  for (const button of powerPanel.querySelectorAll('[data-power]')) {
    button.onclick = () => power(button.dataset.power);
  }
  buttons();
  return {start: () => refresh(true), stop, state};
}
async function init() {
  if (!session) throw new Error('인증된 관제 URL로 여세요. 터미널에서 monitor를 다시 실행할 수 있습니다.');
  const notice = document.querySelector('#notice');
  async function refreshDevices() {
    const config = await api('/api/devices');
    intervalMs = config.interval * 1000;
    maxViewing = config.max_devices;
    for (const name of config.devices) {
      if (!cards.some(card => card.state.name === name)) cards.push(makeCard(name));
    }
    notice.textContent = cards.length ? cards.length + '대 등록' : '기기 추가에서 나래 MCP 연결정보를 등록하세요.';
    return config;
  }
  const config = await refreshDevices();
  if (config.registration) {
    const panel = document.querySelector('#registration');
    const refresh = document.querySelector('#refresh-devices');
    panel.hidden = refresh.hidden = false;
    panel.open = !cards.length;
    refresh.onclick = () => refreshDevices().catch(error => { notice.textContent = error.message; });
    const form = document.querySelector('#add-device');
    const report = document.querySelector('#register-status');
    form.onsubmit = async event => {
      event.preventDefault();
      const button = form.querySelector('button');
      const values = new FormData(form);
      form.elements.connection.value = '';
      button.disabled = true;
      try {
        const result = await api('/api/register', Object.fromEntries(values));
        form.reset();
        report.textContent = result.device + ' 등록 완료';
        await refreshDevices();
      } catch (error) { report.textContent = error.message; }
      finally { button.disabled = false; }
    };
  }
  document.querySelector('#start-all').onclick = () => cards.forEach(c => { if (!c.state.active) c.start(); });
  document.querySelector('#stop-all').onclick = () => cards.forEach(c => c.stop());
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      // A hidden tab stops viewing and discards cached frames. Resume is explicit.
      cards.forEach(c => c.stop());
      document.querySelector('#notice').textContent = '다른 창으로 이동해 관제를 중지했습니다. 보기 시작을 눌러 다시 연결하세요.';
    }
  });
  window.addEventListener('pagehide', () => {
    for (const c of cards) fetch('/api/device', {method: 'POST', keepalive: true,
      headers: {'X-Narae-Session': session, 'Content-Type': 'application/json'},
      body: JSON.stringify({device: c.state.name, operation: 'stop'})}).catch(() => {});
  });
}
init().catch(e => { document.querySelector('#notice').textContent = e.message; });
