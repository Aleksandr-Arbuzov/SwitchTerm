/* SwitchTerm — фронтенд */
'use strict';

let bridgeMode = 'http'; // 'pywebview' | 'http'
const $ = (id) => document.getElementById(id);

async function apiCall(method, ...args) {
  if (bridgeMode === 'pywebview') {
    return await window.pywebview.api[method](...args);
  }
  const resp = await fetch(`/api/${method}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ args }),
  });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return await resp.json();
}

function waitBridge() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) {
      bridgeMode = 'pywebview';
      return resolve();
    }
    let done = false;
    const finish = (mode) => {
      if (done) return;
      done = true;
      bridgeMode = mode;
      resolve();
    };
    window.addEventListener('pywebviewready', () => finish('pywebview'), { once: true });
    // Если за 900 мс pywebview не появился — работаем через HTTP-сервер
    setTimeout(() => finish(window.pywebview && window.pywebview.api ? 'pywebview' : 'http'), 900);
  });
}

// ---------------- State ----------------
const VENDORS = ['Huawei', 'Cisco', 'SNR', 'D-Link', 'BDCOM', 'TP-Link'];
const VENDOR_SHORT = { Huawei: 'HW', Cisco: 'CS', SNR: 'SNR', 'D-Link': 'DL', BDCOM: 'BD', 'TP-Link': 'TP' };
const VENDOR_DEFAULT_SETS = {
  common: ['enable', 'show running-config', '?'],
  Huawei: ['system-view', 'display current-configuration', 'display interface brief', 'display mac-address', 'screen-length 0 temporary', 'quit'],
  Cisco: ['enable', 'terminal length 0', 'show running-config', 'show interfaces status', 'show mac address-table', 'show ip arp'],
  SNR: ['enable', 'terminal length 0', 'show running-config', 'show interfaces status', 'show mac address-table'],
  'D-Link': ['enable', 'disable clipaging', 'show switch', 'show port', 'show fdb', 'config terminal'],
  BDCOM: ['enable', 'terminal length 0', 'show running-config', 'show interface brief', 'show mac address-table'],
  'TP-Link': ['enable', 'show running-config', 'show interface status', 'show mac address-table'],
};

function vendorClass(v) {
  return 'vendor-' + String(v || '').toLowerCase().replace(/[^a-z0-9]+/g, '-');
}

const state = {
  settings: {},
  nodes: [],
  dataDir: '',
  logsDir: '',
  selectedNodeId: null,
  filter: '',
  expanded: new Set(JSON.parse(localStorage.getItem('st_expanded') || '[]')),
  expandedInitialized: !!localStorage.getItem('st_expanded'),
  sessions: new Map(), // sid -> {term, fit, meta, pane, tab, state, detail}
  activeSid: null,
  lastConnectAt: {},
  liveSig: '',
  recents: JSON.parse(localStorage.getItem('st_recents') || '[]'),
  favOpen: localStorage.getItem('st_favOpen') !== '0',
  recentsOpen: localStorage.getItem('st_recOpen') !== '0',
  tcpResults: {},
  lastQcKey: '',
};

function getNodePath(n) {
  const parts = [n.name || n.ip || ''];
  const f = n.id ? findNode(n.id) : null;
  let p = f ? f.parent : null;
  while (p) { parts.unshift(p.name); p = findNode(p.id)?.parent || null; }
  return parts.join(' → ');
}

function pushRecent(n) {
  const entry = { id: n.id, ip: n.ip, name: n.name || n.ip, ts: Date.now() };
  state.recents = [entry, ...state.recents.filter((r) => r.ip !== n.ip)].slice(0, 8);
  try { localStorage.setItem('st_recents', JSON.stringify(state.recents)); } catch (e) {}
}

function toggleStar(n) {
  n.starred = !n.starred;
  saveTree().then(renderTree);
}

function saveExpanded() {
  try { localStorage.setItem('st_expanded', JSON.stringify([...state.expanded])); } catch (e) {}
}

// ---------------- Utils ----------------
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function uid() {
  return Math.random().toString(16).slice(2, 12);
}
function toast(msg, type = 'info', duration = 4200) {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  $('toastContainer').appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .25s'; setTimeout(() => el.remove(), 260); }, duration);
}

function walkNodes(list, fn, parent = null) {
  for (const n of list || []) {
    if (fn(n, parent) === false) return false;
    if (n.type === 'group') {
      if (walkNodes(n.children || [], fn, n) === false) return false;
    }
  }
  return true;
}

function findNode(id, list = state.nodes, parent = null) {
  for (const n of list || []) {
    if (n.id === id) return { node: n, list, parent };
    if (n.type === 'group') {
      const r = findNode(id, n.children || [], n);
      if (r) return r;
    }
  }
  return null;
}

function countSwitches(node) {
  if (node.type === 'switch') return 1;
  return (node.children || []).reduce((acc, ch) => acc + countSwitches(ch), 0);
}

function isDescendant(group, id) {
  for (const ch of group.children || []) {
    if (ch.id === id) return true;
    if (ch.type === 'group' && isDescendant(ch, id)) return true;
  }
  return false;
}

function isNodeLive(node) {
  for (const s of state.sessions.values()) {
    if (s.state !== 'connected' && s.state !== 'connecting') continue;
    if ((node.id && s.meta.node_id === node.id) || (node.ip && s.meta.host === node.ip)) return true;
  }
  return false;
}

// ---------------- Tree ----------------
function getGroupsFlat() {
  const out = [];
  const visit = (list, path) => {
    for (const n of list || []) {
      if (n.type === 'group') {
        out.push({ id: n.id, label: (path ? path + ' / ' : '') + n.name });
        visit(n.children || [], (path ? path + ' / ' : '') + n.name);
      }
    }
  };
  visit(state.nodes, '');
  return out;
}

function nodeMatchesFilter(n, q) {
  if (!q) return true;
  const s = `${n.name || ''} ${n.ip || ''} ${n.notes || ''} ${n.login || ''} ${n.vendor || ''}`.toLowerCase();
  return s.includes(q);
}

function subtreeVisible(n, q) {
  if (!q) return true;
  if (nodeMatchesFilter(n, q)) return true;
  if (n.type === 'group') return (n.children || []).some((c) => subtreeVisible(c, q));
  return false;
}

function renderTree() {
  const container = $('tree');
  const q = state.filter.trim().toLowerCase();
  container.innerHTML = '';

  if (!q) {
    const starred = [];
    walkNodes(state.nodes, (n) => { if (n.type === 'switch' && n.starred) starred.push(n); });
    if (starred.length) {
      renderVirtualSection(container, 'fav', `⭐ Избранное (${starred.length})`, starred, state.favOpen, (v) => {
        state.favOpen = v; localStorage.setItem('st_favOpen', v ? '1' : '0');
      });
    }
    const recentNodes = [];
    for (const r of state.recents) {
      const found = (r.id && findNode(r.id)?.node) || null;
      let target = found && found.type === 'switch' ? found : null;
      if (!target && r.ip) walkNodes(state.nodes, (n) => { if (!target && n.type === 'switch' && n.ip === r.ip) target = n; });
      if (target && !recentNodes.some((x) => x.id === target.id)) recentNodes.push(target);
      if (recentNodes.length >= 8) break;
    }
    if (recentNodes.length) {
      renderVirtualSection(container, 'rec', `🕘 Недавние (${recentNodes.length})`, recentNodes, state.recentsOpen, (v) => {
        state.recentsOpen = v; localStorage.setItem('st_recOpen', v ? '1' : '0');
      });
    }
    if (starred.length || recentNodes.length) {
      const sep = document.createElement('div');
      sep.className = 'tree-section-sep';
      container.appendChild(sep);
    }
  }

  const treeRoot = document.createElement('div');
  treeRoot.className = 'tree-children root-children';
  renderList(state.nodes, treeRoot, q, 0);
  container.appendChild(treeRoot);

  if (q) {
    let cnt = 0;
    walkNodes(state.nodes, (n) => { if (n.type === 'switch' && nodeMatchesFilter(n, q)) cnt++; });
    $('treeHint').innerHTML = `Найдено коммутаторов: <b>${cnt}</b>`;
  } else {
    const modeTxt = state.settings.single_click_connect !== false
      ? 'Клик по коммутатору — подключиться'
      : 'Двойной клик — подключиться';
    $('treeHint').innerHTML = `${modeTxt}. ПКМ — меню.`;
  }

  if (!container.querySelector('.tree-node-row, .tree-group-row')) {
    const empty = document.createElement('div');
    empty.className = 'tree-empty';
    empty.innerHTML = q
      ? 'По запросу ничего не найдено'
      : 'Дерево пусто.<br>Добавьте группы/коммутаторы или импортируйте CSV / Excel.<br><button class="btn btn-sm btn-primary" id="emptyImportBtn">Импорт списка</button>';
    container.appendChild(empty);
    const btn = $('emptyImportBtn');
    if (btn) btn.onclick = () => startImportFlow();
  }

  // Перетаскивание в корень
  treeRoot.ondragover = (e) => {
    if (e.target === treeRoot || e.target === container) { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }
  };
  treeRoot.ondrop = (e) => {
    if (e.target !== treeRoot && e.target !== container) return;
    e.preventDefault();
    const id = e.dataTransfer.getData('text/plain');
    moveNodeToGroup(id, null);
  };

  let totalSw = 0;
  walkNodes(state.nodes, (n) => { if (n.type === 'switch') totalSw++; });
  $('statSwitches').textContent = `${totalSw} комм.`;
}

function renderVirtualSection(container, key, title, nodes, open, onToggle) {
  const hdr = document.createElement('div');
  hdr.className = 'tree-section-header';
  hdr.dataset.section = key;
  hdr.innerHTML = `<span style="font-size:10px;display:inline-block;transform:rotate(${open ? 90 : 0}deg)">▶</span> ${esc(title)}`;
  hdr.onclick = () => { onToggle(!open); renderTree(); };
  container.appendChild(hdr);
  if (open) {
    const box = document.createElement('div');
    box.className = 'tree-children';
    for (const n of nodes) createSwitchRow(n, box, true);
    container.appendChild(box);
  }
}

function naturalCompare(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'ru', { numeric: true, sensitivity: 'base' });
}

function ipCompare(a, b) {
  const pa = String(a || '').split(':')[0].split('.').map((x) => parseInt(x, 10));
  const pb = String(b || '').split(':')[0].split('.').map((x) => parseInt(x, 10));
  const okA = pa.length === 4 && pa.every((v) => !isNaN(v));
  const okB = pb.length === 4 && pb.every((v) => !isNaN(v));
  if (okA && okB) {
    for (let i = 0; i < 4; i++) if (pa[i] !== pb[i]) return pa[i] - pb[i];
    return 0;
  }
  return naturalCompare(a, b);
}

function sortNodesForDisplay(list) {
  const arr = (list || []).slice();
  const mode = state.settings.sort_mode || 'name';
  if (mode === 'none') return arr;
  return arr.sort((a, b) => {
    if (a.type !== b.type) return a.type === 'group' ? -1 : 1;
    if (mode === 'ip' && a.type === 'switch') return ipCompare(a.ip, b.ip) || naturalCompare(a.name, b.name);
    return naturalCompare(a.name, b.name) || ipCompare(a.ip, b.ip);
  });
}

function renderList(list, parentEl, q, depth) {
  for (const n of sortNodesForDisplay(list)) {
    if (q && !subtreeVisible(n, q)) continue;
    if (n.type === 'group') {
      const row = document.createElement('div');
      row.className = 'tree-group-row' + (state.selectedNodeId === n.id ? ' selected' : '');
      row.dataset.id = n.id;
      const isOpen = q ? true : state.expanded.has(n.id);
      const cnt = countSwitches(n);
      row.title = `${getNodePath(n)}\nПКМ — меню: подгруппы, массовое создание кварталов, проверка доступности`;
      row.innerHTML = `
        <span class="t-arrow ${isOpen ? 'open' : ''}">▶</span>
        <span class="t-icon">${folderSvg(isOpen)}</span>
        <span class="t-label t-group-name" title="${esc(n.name)}">${esc(n.name)}</span>
        <span class="t-count">${cnt}</span>
        <div class="tree-actions">
          <button class="mini-btn" data-act="add-grp" title="Добавить подгруппу / квартал внутрь «${esc(n.name)}»">+ папка</button>
          <button class="mini-btn" data-act="add-sw" title="Добавить коммутатор в эту группу">+</button>
          <button class="mini-btn" data-act="edit" title="Переименовать / переместить группу">✎</button>
        </div>`;
      attachRowDnD(row, n);

      row.onclick = (e) => {
        const act = e.target.closest('[data-act]')?.dataset.act;
        if (act === 'add-sw') { openSwitchModal(null, n.id); return; }
        if (act === 'add-grp') { openGroupModal(null, n.id); return; }
        if (act === 'edit') { openGroupModal(n); return; }
        state.selectedNodeId = n.id;
        if (state.expanded.has(n.id)) state.expanded.delete(n.id);
        else state.expanded.add(n.id);
        saveExpanded();
        renderTree();
      };
      row.oncontextmenu = (e) => { e.preventDefault(); openGroupContextMenu(e.clientX, e.clientY, n); };

      parentEl.appendChild(row);
      if (isOpen) {
        const ch = document.createElement('div');
        ch.className = 'tree-children';
        const childQ = (q && nodeMatchesFilter(n, q)) ? '' : q;
        renderList(n.children || [], ch, childQ, depth + 1);
        parentEl.appendChild(ch);
      }
    } else {
      createSwitchRow(n, parentEl, false);
    }
  }
}

function createSwitchRow(n, parentEl, virtual) {
  const row = document.createElement('div');
  row.className = 'tree-node-row' + (state.selectedNodeId === n.id ? ' selected' : '');
  row.dataset.id = n.id;
  row.dataset.ip = n.ip || '';
  const proto = (n.protocol || 'telnet').toLowerCase();
  const defaultPort = proto === 'ssh' ? state.settings.ssh_port : state.settings.telnet_port;
  const showPort = n.port && Number(n.port) !== Number(defaultPort);
  const hasCustomLogin = !!(n.login || n.password);
  const live = isNodeLive(n);
  const tcp = n.ip ? state.tcpResults[n.ip] : null;
  const vendorBadge = n.vendor
    ? `<span class="badge badge-vendor ${vendorClass(n.vendor)}" title="Вендор: ${esc(n.vendor)}">${esc(VENDOR_SHORT[n.vendor] || String(n.vendor).slice(0, 4))}</span>`
    : '';
  const fullPath = getNodePath(n);
  row.title = `${fullPath}\nIP: ${n.ip}${showPort ? ':' + n.port : ''}` + (n.vendor ? `\nВендор: ${n.vendor}` : '') + (n.notes ? `\n${n.notes}` : '') + '\nПКМ — меню, ☆ — в избранное';
  row.innerHTML = `
    <span class="t-arrow"></span>
    <span class="t-icon" style="color:${proto === 'ssh' ? '#c4b5fd' : '#34d399'}">${switchSvg()}</span>
    <span class="t-label">
      <span class="t-sw-name">${esc(n.name)}</span>
      <span class="t-sw-ip">${esc(n.ip || '')}${n.autologin === false ? ' · ручной вход' : ''}</span>
    </span>
    <span class="t-badges">
      ${tcp ? `<span class="net-dot ${tcp.ok ? 'up' : 'down'}" title="Порт ${tcp.port} ${tcp.ok ? 'доступен (' + tcp.ms + ' мс)' : 'НЕ доступен'}"></span>` : ''}
      ${live ? '<span class="live-dot" title="Есть открытая сессия"></span>' : ''}
      ${n.starred ? '<span class="star-mini" title="В избранном">★</span>' : ''}
      ${vendorBadge}
      ${showPort ? `<span class="badge badge-port" title="Нестандартный порт">:${n.port}</span>` : ''}
      ${hasCustomLogin ? '<span class="badge badge-cred" title="Свой логин/пароль для этого коммутатора">ключ</span>' : ''}
      <span class="badge badge-${proto}">${proto === 'ssh' ? 'SSH' : 'TEL'}</span>
    </span>
    <div class="tree-actions">
      <button class="mini-btn ${n.starred ? 'star-mini' : ''}" data-act="star" title="${n.starred ? 'Убрать из избранного' : 'Добавить в избранное'}">${n.starred ? '★' : '☆'}</button>
      <button class="mini-btn" data-act="edit" title="Редактировать (без подключения)">✎</button>
    </div>`;
  if (!virtual) attachRowDnD(row, n);

  let lastClick = 0;
  row.onclick = (e) => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    state.selectedNodeId = n.id;
    if (act === 'star') { toggleStar(n); return; }
    if (act === 'edit') { openSwitchModal(n); return; }
    document.querySelectorAll('.tree-node-row.selected').forEach((el) => el.classList.remove('selected'));
    row.classList.add('selected');
    const now = Date.now();
    if (now - lastClick < 350) return;
    lastClick = now;
    if (state.settings.single_click_connect !== false) {
      connectToNode(n);
    }
  };
  row.ondblclick = (e) => {
    if (e.target.closest('[data-act]')) return;
    connectToNode(n);
  };
  row.oncontextmenu = (e) => { e.preventDefault(); openSwitchContextMenu(e.clientX, e.clientY, n); };
  parentEl.appendChild(row);
}

function folderSvg(open) {
  return open
    ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#fbbf24" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" fill="rgba(251,191,36,0.18)"/><path d="M3 10h18"/></svg>'
    : '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#fbbf24" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" fill="rgba(251,191,36,0.12)"/></svg>';
}
function switchSvg() {
  return '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="2" y="8" width="20" height="8" rx="1.5"/><path d="M6 12h1M9.5 12h1M13 12h1M16.5 12h1"/></svg>';
}

function attachRowDnD(row, n) {
  row.draggable = true;
  row.ondragstart = (e) => {
    e.dataTransfer.setData('text/plain', n.id);
    e.dataTransfer.effectAllowed = 'move';
    e.stopPropagation();
  };
  if (n.type === 'group') {
    row.ondragover = (e) => {
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = 'move';
      row.classList.add('drop-target');
    };
    row.ondragleave = () => row.classList.remove('drop-target');
    row.ondrop = (e) => {
      e.preventDefault();
      e.stopPropagation();
      row.classList.remove('drop-target');
      const draggedId = e.dataTransfer.getData('text/plain');
      moveNodeToGroup(draggedId, n.id);
    };
  }
}

function scrollToTreeNode(id) {
  if (!id) return;
  const el = document.querySelector(`#tree [data-id="${id}"]`);
  if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
}

function moveNodeToGroup(draggedId, targetGroupId) {
  if (!draggedId || draggedId === targetGroupId) return;
  const found = findNode(draggedId);
  if (!found) return;
  const { node, list } = found;
  if (node.type === 'group' && targetGroupId) {
    if (isDescendant(node, targetGroupId)) { toast('Нельзя вложить группу саму в себя', 'warn'); return; }
  }
  const targetNode = targetGroupId ? findNode(targetGroupId)?.node : null;
  if (targetGroupId && !targetNode) return;
  const targetList = targetGroupId ? (targetNode.children || (targetNode.children = [])) : state.nodes;
  if (list === targetList) {
    if (targetGroupId) { state.expanded.add(targetGroupId); saveExpanded(); renderTree(); }
    return;
  }
  const idx = list.indexOf(node);
  if (idx >= 0) list.splice(idx, 1);
  if (targetGroupId) state.expanded.add(targetGroupId);
  targetList.push(node);
  saveExpanded();
  renderTree();
  scrollToTreeNode(draggedId);
  Promise.resolve(saveTree()).then(() => {
    renderTree();
    scrollToTreeNode(draggedId);
  });
}

async function saveTree() {
  const res = await apiCall('save_tree', state.nodes);
  if (res && res.ok) state.nodes = res.nodes;
}

// ---------------- Context menus ----------------
function showCtxMenu(x, y, items) {
  const menu = $('contextMenu');
  menu.innerHTML = '';
  for (const it of items) {
    if (it === 'sep') {
      const s = document.createElement('div'); s.className = 'ctx-sep'; menu.appendChild(s);
      continue;
    }
    const d = document.createElement('div');
    d.className = 'ctx-item' + (it.danger ? ' danger' : '');
    d.textContent = it.label;
    d.onclick = () => { hideCtxMenu(); it.action(); };
    menu.appendChild(d);
  }
  menu.classList.remove('hidden');
  const rect = menu.getBoundingClientRect();
  menu.style.left = Math.min(x, window.innerWidth - rect.width - 8) + 'px';
  menu.style.top = Math.min(y, window.innerHeight - rect.height - 8) + 'px';
}
function hideCtxMenu() { $('contextMenu').classList.add('hidden'); }

function openSwitchContextMenu(x, y, n) {
  showCtxMenu(x, y, [
    { label: `Подключиться по Telnet (${n.ip}) — новая вкладка`, action: () => connectToNode(n, 'telnet', true) },
    { label: 'Подключиться по SSH — новая вкладка', action: () => connectToNode(n, 'ssh', true) },
    'sep',
    { label: n.starred ? '★ Убрать из избранного' : '☆ Добавить в избранное', action: () => toggleStar(n) },
    { label: 'Редактировать', action: () => openSwitchModal(n) },
    { label: 'Копировать IP', action: () => { navigator.clipboard.writeText(n.ip || ''); toast('IP скопирован: ' + n.ip, 'info', 1800); } },
    { label: 'Пинг', action: () => runPing(n.ip) },
    { label: 'Проверить порт (TCP)', action: async () => {
      const r = await apiCall('check_tcp', n.ip, n.port || (n.protocol === 'ssh' ? state.settings.ssh_port : state.settings.telnet_port));
      toast(r.message, r.ok ? 'success' : 'error');
    } },
    { label: 'Дублировать', action: () => {
      const f = findNode(n.id);
      const copy = JSON.parse(JSON.stringify(n));
      copy.id = uid(); copy.name = (n.name || n.ip) + ' (копия)';
      f.list.push(copy);
      saveTree().then(renderTree);
    } },
    'sep',
    { label: 'Удалить', danger: true, action: () => confirmDeleteSwitch(n) },
  ]);
}

function setBranchExpanded(node, open) {
  if (node.type !== 'group') return;
  if (open) state.expanded.add(node.id); else state.expanded.delete(node.id);
  walkNodes(node.children || [], (ch) => {
    if (ch.type === 'group') { if (open) state.expanded.add(ch.id); else state.expanded.delete(ch.id); }
  });
}

function openGroupContextMenu(x, y, n) {
  showCtxMenu(x, y, [
    { label: 'Добавить коммутатор сюда', action: () => openSwitchModal(null, n.id) },
    { label: 'Добавить подгруппу / квартал сюда', action: () => openGroupModal(null, n.id) },
    { label: 'Массово создать кварталы...', action: () => openBulkQuartersModal(n) },
    'sep',
    { label: 'Проверить доступность в группе (⚡)', action: () => runTcpCheck(n) },
    'sep',
    { label: 'Переименовать / переместить', action: () => openGroupModal(n) },
    { label: 'Развернуть всю ветку', action: () => { setBranchExpanded(n, true); saveExpanded(); renderTree(); } },
    { label: 'Свернуть всю ветку', action: () => { setBranchExpanded(n, false); saveExpanded(); renderTree(); } },
    'sep',
    { label: `Удалить группу (${countSwitches(n)} комм.)`, danger: true, action: () => confirmDeleteGroup(n) },
  ]);
}

function parseQuarterNumbers(text) {
  const out = new Set();
  const tokens = String(text || '').split(/[\s,;]+/).filter(Boolean);
  for (const tok of tokens) {
    const m = tok.match(/^(\d+)\s*[-–—]\s*(\d+)$/);
    if (m) {
      let a = parseInt(m[1], 10), b = parseInt(m[2], 10);
      if (a > b) [a, b] = [b, a];
      if (b - a > 1000) return { error: `Слишком большой диапазон: ${tok} (максимум 1000)` };
      for (let i = a; i <= b; i++) out.add(i);
    } else if (/^\d+$/.test(tok)) {
      out.add(parseInt(tok, 10));
    } else {
      return { error: `Не понял номер: «${tok}». Пример: 39-45, 51, 176` };
    }
  }
  const sorted = [...out].sort((a, b) => a - b);
  return { nums: sorted };
}

function openBulkQuartersModal(parentGroup) {
  const curParentId = parentGroup ? parentGroup.id : '';
  openModal({
    title: 'Массовое создание кварталов (подгрупп)',
    bodyHtml: `
      <div class="form-field">
        <label>Куда создавать (родительская папка — например, район)</label>
        <select id="bqParent">${groupSelectOptions(curParentId)}</select>
        <input id="bqNewParent" placeholder="Путь новой папки, например: Район Центральный/Северный район" style="margin-top:6px;display:none">
      </div>
      <div class="radio-row">
        <label><input type="radio" name="bqMode" value="nums" checked> По номерам / диапазонам</label>
        <label><input type="radio" name="bqMode" value="list"> Своим списком названий</label>
      </div>
      <div id="bqNumsBox">
        <div class="form-field">
          <label>Номера и диапазоны (через запятую или пробел)</label>
          <input id="bqNums" placeholder="39-45, 51, 73, 77, 176" value="39-45">
        </div>
        <div class="form-field">
          <label>Шаблон названия — <code>{n}</code> заменяется на номер</label>
          <input id="bqTemplate" value="{n} квартал">
        </div>
      </div>
      <div id="bqListBox" class="form-field" style="display:none">
        <label>Названия — по одному в строке</label>
        <textarea id="bqList" rows="7" placeholder="12 квартал&#10;73, 77 квартал&#10;176 квартал"></textarea>
      </div>
      <div class="form-hint" id="bqPreview">—</div>`,
    buttons: [
      { label: 'Отмена', action: closeModal },
      { label: 'Создать', cls: 'btn-primary', action: async () => {
        let names = [];
        const mode = document.querySelector('input[name="bqMode"]:checked').value;
        if (mode === 'nums') {
          const p = parseQuarterNumbers($('bqNums').value);
          if (p.error) { toast(p.error, 'warn'); return; }
          if (!p.nums.length) { toast('Укажите хотя бы один номер', 'warn'); return; }
          const tpl = $('bqTemplate').value.trim() || '{n} квартал';
          names = p.nums.map((n) => tpl.includes('{n}') ? tpl.replaceAll('{n}', String(n)) : `${n} ${tpl}`);
        } else {
          names = $('bqList').value.split('\n').map((s) => s.trim()).filter(Boolean);
        }
        names = [...new Set(names)];
        if (!names.length) { toast('Список пуст', 'warn'); return; }

        let parentId = $('bqParent').value;
        let targetList;
        let expandId = null;
        if (parentId === '__new__') {
          const parts = $('bqNewParent').value.split(/[\\/]+/).map((s) => s.trim()).filter(Boolean);
          if (!parts.length) { toast('Введите путь новой папки', 'warn'); return; }
          targetList = buildGroupPath(state.nodes, parts);
        } else if (!parentId) {
          targetList = state.nodes;
        } else {
          const t = findNode(parentId);
          if (!t) { toast('Группа не найдена', 'error'); return; }
          targetList = t.node.children || (t.node.children = []);
          expandId = t.node.id;
        }
        const existing = new Set(targetList.filter((n) => n.type === 'group').map((n) => n.name.trim().toLowerCase()));
        let created = 0, skipped = 0;
        for (const name of names) {
          if (existing.has(name.toLowerCase())) { skipped++; continue; }
          const g = { id: uid(), type: 'group', name, children: [] };
          targetList.push(g);
          existing.add(name.toLowerCase());
          created++;
          if (!parentId && parentId !== '__new__') state.expanded.add(g.id);
        }
        if (expandId) {
          state.expanded.add(expandId);
          const f = findNode(expandId);
          let p = f ? f.parent : null;
          while (p) { state.expanded.add(p.id); p = findNode(p.id)?.parent || null; }
        }
        saveExpanded();
        closeModal();
        await saveTree();
        renderTree();
        toast(`Кварталы созданы: ${created}${skipped ? `, уже было (пропущено): ${skipped}` : ''}`, 'success', 4500);
      } },
    ],
    onMount: () => {
      const updatePreview = () => {
        const mode = document.querySelector('input[name="bqMode"]:checked').value;
        $('bqNumsBox').style.display = mode === 'nums' ? '' : 'none';
        $('bqListBox').style.display = mode === 'list' ? '' : 'none';
        if (mode === 'nums') {
          const p = parseQuarterNumbers($('bqNums').value);
          if (p.error) { $('bqPreview').textContent = p.error; return; }
          const tpl = $('bqTemplate').value.trim() || '{n} квартал';
          const sample = p.nums.slice(0, 5).map((n) => tpl.includes('{n}') ? tpl.replaceAll('{n}', String(n)) : `${n} ${tpl}`);
          $('bqPreview').textContent = `Будет создано папок: ${p.nums.length}. Примеры: ${sample.join(', ')}${p.nums.length > 5 ? '...' : ''}`;
        } else {
          const cnt = $('bqList').value.split('\n').map((s) => s.trim()).filter(Boolean).length;
          $('bqPreview').textContent = `Строк в списке: ${cnt}`;
        }
      };
      document.querySelectorAll('input[name="bqMode"]').forEach((r) => { r.onchange = updatePreview; });
      $('bqNums').oninput = updatePreview;
      $('bqTemplate').oninput = updatePreview;
      $('bqList').oninput = updatePreview;
      $('bqParent').onchange = () => { $('bqNewParent').style.display = $('bqParent').value === '__new__' ? 'block' : 'none'; };
      updatePreview();
    },
  });
}

document.addEventListener('click', (e) => {
  if (!e.target.closest('#contextMenu')) hideCtxMenu();
  if (!e.target.closest('.menu-wrap')) $('exportMenu').classList.add('hidden');
});

// ---------------- Credentials ----------------
let credSaveTimer = null;
function currentCreds() {
  return {
    login: $('globalLogin').value.trim(),
    password: $('globalPassword').value,
    remember: $('rememberPwd').checked,
  };
}
async function persistCreds() {
  const c = currentCreds();
  await apiCall('save_credentials', c.login, c.password, c.remember);
}
function scheduleCredsSave() {
  clearTimeout(credSaveTimer);
  credSaveTimer = setTimeout(() => persistCreds().catch(() => {}), 400);
}

async function quickConnect(raw) {
  raw = (raw || '').trim();
  if (!raw) return;
  let host = raw, port = null;
  if (raw.includes(':') && raw.split(':').length === 2) {
    const [h, p] = raw.split(':');
    if (/^\d+$/.test(p)) { host = h.trim(); port = parseInt(p, 10); }
  }
  await persistCreds();
  const proto = $('defaultProtocol').value || 'telnet';
  const res = await apiCall('connect', { host, port, protocol: proto, name: host, autologin: true });
  if (!res.ok) { toast(res.error || 'Ошибка подключения', 'error'); return; }
  createSessionTab(res.sid, res.meta);
  $('quickConnectInput').value = '';
}

async function connectToNode(n, overrideProto = null, forceNew = false) {
  const defaultProto = $('defaultProtocol').value || 'telnet';
  let proto = overrideProto || n.protocol || defaultProto;
  const key = n.id + ':' + proto;
  const now = Date.now();
  if (now - (state.lastConnectAt[key] || 0) < 350) return;
  state.lastConnectAt[key] = now;

  // Повторный клик по тому же коммутатору открывает уже существующую вкладку, а не плодит дубли
  if (!forceNew) {
    for (const [sid, s] of state.sessions) {
      if (s.meta && s.meta.node_id === n.id && s.meta.protocol === proto) {
        if (s.state === 'connected' || s.state === 'connecting') {
          activateTab(sid);
          toast(`Вкладка для ${n.ip} уже открыта — переключился на неё`, 'info', 1800);
          return;
        }
        doCloseTab(sid); // закрытая/упавшая сессия убирается, ниже откроется чистая
      }
    }
  }

  await persistCreds();
  let port = n.port || null;
  if (overrideProto && overrideProto !== (n.protocol || defaultProto)) {
    port = overrideProto === 'ssh' ? state.settings.ssh_port : state.settings.telnet_port;
  }

  const res = await apiCall('connect', {
    node_id: n.id,
    name: n.name || n.ip,
    host: n.ip,
    port: port,
    protocol: proto,
    login: n.login || '',
    password: n.password || '',
    autologin: n.autologin !== false,
    vendor: n.vendor || '',
    backspace: n.backspace || '',
  });
  if (!res.ok) {
    toast(res.error || 'Ошибка подключения', 'error');
    return;
  }
  pushRecent(n);
  createSessionTab(res.sid, res.meta);
}

// ---------------- Sessions & Terminals ----------------
let termBgDataUrl = '';

function hexToRgba(hex, alpha) {
  const m = String(hex || '').replace('#', '');
  const full = m.length === 3 ? m.split('').map((c) => c + c).join('') : m;
  const r = parseInt(full.slice(0, 2), 16) || 0;
  const g = parseInt(full.slice(2, 4), 16) || 0;
  const b = parseInt(full.slice(4, 6), 16) || 0;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function hasTermBgImage() {
  return !!(termBgDataUrl && state.settings.term_bg_image);
}

function termDimAlpha() {
  const v = Number(state.settings.term_bg_dim);
  return Math.min(0.85, Math.max(0, isNaN(v) ? 0.45 : v));
}

function buildTermTheme() {
  const bg = state.settings.term_bg_color || '#0c1017';
  const fg = state.settings.term_fg_color || '#e2e8f0';
  const dim = termDimAlpha();
  return {
    background: hasTermBgImage() ? hexToRgba(state.settings.term_bg_color || '#000000', dim) : bg,
    foreground: fg,
    cursor: fg,
    cursorAccent: bg,
    selectionBackground: 'rgba(56, 189, 248, 0.35)',
    black: '#1e293b', brightBlack: '#64748b',
    red: '#f87171', brightRed: '#fca5a5',
    green: '#4ade80', brightGreen: '#86efac',
    yellow: '#fbbf24', brightYellow: '#fde047',
    blue: '#60a5fa', brightBlue: '#93c5fd',
    magenta: '#c084fc', brightMagenta: '#d8b4fe',
    cyan: '#22d3ee', brightCyan: '#67e8f9',
    white: '#cbd5e1', brightWhite: '#f8fafc',
  };
}

function applyThemeToAll() {
  const theme = buildTermTheme();
  for (const s of state.sessions.values()) {
    s.term.options.theme = theme;
    applyPaneBg(s.pane);
  }
  $('termArea').style.background = state.settings.term_bg_color || '#0c1017';
  applySidebarTheme();
}

function applyPaneBg(pane) {
  if (hasTermBgImage()) {
    pane.style.backgroundImage = `url("${termBgDataUrl}")`;
    pane.style.backgroundSize = 'cover';
    pane.style.backgroundPosition = 'center';
    pane.style.backgroundColor = '#000000';
  } else {
    pane.style.backgroundImage = 'none';
    pane.style.backgroundColor = state.settings.term_bg_color || '#0c1017';
  }
}

function applySidebarTheme() {
  const root = document.documentElement.style;
  root.setProperty('--sb-font-family', state.settings.sidebar_font_family || "'Fira Code', Consolas, monospace");
  root.setProperty('--sb-font-size', (state.settings.sidebar_font_size || 12.5) + 'px');
  root.setProperty('--sb-fg', state.settings.sidebar_fg_color || '#e8eff8');
  root.setProperty('--sb-muted', state.settings.sidebar_muted_color || '#7f94ae');
  root.setProperty('--sb-bg', state.settings.sidebar_bg_color || '#0c1624');
  const sb = $('sidebar');
  if (hasTermBgImage() && state.settings.term_bg_sidebar) {
    sb.style.backgroundImage = `linear-gradient(rgba(8, 18, 32, 0.66), rgba(8, 18, 32, 0.66)), url("${termBgDataUrl}")`;
  } else {
    sb.style.backgroundImage = 'none';
  }
}

async function loadTermBgImage() {
  termBgDataUrl = '';
  if (state.settings.term_bg_image) {
    try {
      const r = await apiCall('get_term_background');
      if (r && r.ok && r.data_url) termBgDataUrl = r.data_url;
    } catch (e) {}
  }
}

function fileToResizedJpegDataUrl(file, maxW = 1920, maxH = 1200) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reject;
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error('Не удалось открыть картинку'));
      img.onload = () => {
        let w = img.width, h = img.height;
        const scale = Math.min(1, maxW / w, maxH / h);
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0, w, h);
        resolve(canvas.toDataURL('image/jpeg', 0.88));
      };
      img.src = String(reader.result);
    };
    reader.readAsDataURL(file);
  });
}

async function reconnectTab(sid) {
  await persistCreds();
  const r = await apiCall('reconnect', sid);
  if (!r || !r.ok) { toast((r && r.error) || 'Ошибка переподключения', 'error'); return; }
  doCloseTab(sid);
  createSessionTab(r.sid, r.meta);
  toast('Переподключаемся...', 'info', 1500);
}

function selectAllActiveTerm() {
  const s = state.sessions.get(state.activeSid);
  if (!s) { toast('Нет активной сессии', 'warn', 1800); return; }
  s.term.selectAll();
  s.term.focus();
  toast('Весь текст выделен. Ctrl+C — скопировать', 'info', 1800);
}

async function copyAllActiveTerm() {
  const s = state.sessions.get(state.activeSid);
  if (!s) { toast('Нет активной сессии — сначала подключитесь', 'warn', 2000); return; }
  s.term.selectAll();
  const text = s.term.getSelection();
  s.term.clearSelection();
  if (!text) { toast('В терминале пока пусто', 'warn', 1800); return; }
  try {
    await navigator.clipboard.writeText(text);
    toast(`Скопировано всё: ${text.length} символов`, 'success', 2000);
  } catch (e) {
    toast('Браузер запретил запись в буфер обмена. Нажмите «Выделить всё» и Ctrl+C', 'warn', 4000);
  }
}

async function toggleActiveBackspace() {
  const s = state.sessions.get(state.activeSid);
  if (!s) { toast('Нет активной сессии', 'warn', 1800); return; }
  const next = s.meta.backspace === 'bs' ? 'del' : 'bs';
  const r = await apiCall('set_backspace', state.activeSid, next);
  if (r && r.ok) {
    s.meta.backspace = r.backspace;
    updateStatusBar();
    toast(`Backspace для этой сессии: ${r.backspace.toUpperCase()} (${r.backspace === 'bs' ? 'D-Link стиль' : 'стандарт'})`, 'success', 2200);
  }
}

async function runTcpCheck(groupNode) {
  const items = [];
  const seen = new Set();
  const add = (n) => {
    if (!n.ip || seen.has(n.ip)) return;
    seen.add(n.ip);
    const proto = (n.protocol || 'telnet').toLowerCase();
    items.push({ ip: n.ip, port: n.port || (proto === 'ssh' ? state.settings.ssh_port : state.settings.telnet_port) });
  };
  if (groupNode && groupNode.type === 'group') {
    walkNodes(groupNode.children || [], (n) => { if (n.type === 'switch') add(n); });
  } else if (state.filter.trim()) {
    const q = state.filter.trim().toLowerCase();
    walkNodes(state.nodes, (n) => { if (n.type === 'switch' && subtreeVisible(n, q)) add(n); });
  } else {
    walkNodes(state.nodes, (n) => { if (n.type === 'switch') add(n); });
  }
  if (!items.length) { toast('В выбранной области нет коммутаторов', 'warn', 2000); return; }
  toast(`Проверяю доступность: ${items.length} шт...`, 'info', 2500);
  const r = await apiCall('check_many_tcp', items);
  if (!r || !r.ok) { toast('Ошибка проверки доступности', 'error'); return; }
  state.tcpResults = { ...state.tcpResults, ...(r.results || {}) };
  renderTree();
  const up = Object.values(r.results || {}).filter((x) => x.ok).length;
  toast(`Проверка завершена: доступно ${up} из ${items.length}. Зелёный кружок — порт открыт, красный — нет ответа.`, up === items.length ? 'success' : 'info', 5000);
}

function createSessionTab(sid, meta) {
  if (state.sessions.has(sid)) { activateTab(sid); return; }

  const tab = document.createElement('div');
  tab.className = 'tab state-connecting';
  tab.dataset.sid = sid;
  tab.title = `${meta.name} (${meta.host}:${meta.port})${meta.vendor ? ' [' + meta.vendor + ']' : ''} — двойной клик: переподключить`;
  tab.innerHTML = `<span class="tab-dot"></span><span class="tab-title">${esc(meta.name)}</span><button class="tab-close" title="Закрыть сессию">×</button>`;
  tab.onclick = (e) => {
    if (e.target.classList.contains('tab-close')) { closeSessionTab(sid); return; }
    activateTab(sid);
  };
  tab.ondblclick = async (e) => {
    if (e.target.classList.contains('tab-close')) return;
    await reconnectTab(sid);
  };
  tab.oncontextmenu = (e) => {
    e.preventDefault();
    showCtxMenu(e.clientX, e.clientY, [
      { label: 'Переподключить (актуальные логин/пароль)', action: () => reconnectTab(sid) },
      { label: 'Повторить автовход (логин/пароль)', action: () => retryAutologin(sid) },
      { label: 'Выделить всё', action: () => { const s = state.sessions.get(sid); if (s) { s.term.selectAll(); s.term.focus(); } } },
      { label: 'Копировать всё', action: async () => {
        const s = state.sessions.get(sid); if (!s) return;
        s.term.selectAll(); const t = s.term.getSelection(); s.term.clearSelection();
        await navigator.clipboard.writeText(t).catch(() => {}); toast(`Скопировано: ${t.length} символов`, 'success', 1800);
      } },
      { label: 'Очистить экран', action: () => { const s = state.sessions.get(sid); if (s) s.term.clear(); } },
      { label: 'Копировать IP', action: () => navigator.clipboard.writeText(meta.host) },
      { label: 'Пинг', action: () => runPing(meta.host) },
      'sep',
      { label: 'Закрыть эту сессию', action: () => closeSessionTab(sid) },
      { label: 'Закрыть все остальные', action: () => {
        for (const k of [...state.sessions.keys()]) if (k !== sid) doCloseTab(k);
        activateTab(sid);
      } },
    ]);
  };
  $('tabsBar').appendChild(tab);

  const pane = document.createElement('div');
  pane.className = 'term-pane';
  applyPaneBg(pane);
  const hostDiv = document.createElement('div');
  hostDiv.className = 'term-host';
  pane.appendChild(hostDiv);
  $('termArea').appendChild(pane);
  $('welcomeScreen').style.display = 'none';

  const term = new Terminal({
    fontFamily: state.settings.font_family || 'Consolas, monospace',
    fontSize: state.settings.font_size || 14,
    cursorBlink: true,
    cursorStyle: 'block',
    scrollback: 20000,
    convertEol: false,
    allowTransparency: true,
    theme: buildTermTheme(),
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  try {
    const u11 = new Unicode11.Unicode11Addon();
    term.loadAddon(u11);
    term.unicode.activeVersion = '11';
  } catch (e) {}

  term.open(hostDiv);

  term.onData((data) => {
    apiCall('send_input', sid, data).catch(() => {});
  });

  // Вставка Ctrl+V / Shift+Insert напрямую из DOM-события paste: работает без запросов разрешения буфера обмена.
  hostDiv.addEventListener('paste', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    const cd = ev.clipboardData;
    const text = cd ? (cd.getData('text/plain') || cd.getData('text') || '') : '';
    if (text) pasteTextToSession(sid, text);
  }, true);

  term.attachCustomKeyEventHandler((ev) => {
    if (ev.type !== 'keydown') return true;
    const k = ev.key.toLowerCase();
    if (ev.ctrlKey && ev.shiftKey && k === 'a') {
      term.selectAll();
      return false;
    }
    if ((ev.ctrlKey && k === 'v') || (ev.shiftKey && ev.key === 'Insert')) {
      return true; // отдаём браузерному событию paste (обрабатывается выше без всплывающих окон)
    }
    if (ev.ctrlKey && !ev.shiftKey && k === 'c') {
      if (term.hasSelection()) {
        navigator.clipboard.writeText(term.getSelection()).catch(() => {});
        term.clearSelection();
        return false;
      }
      return true; // отправляет \x03 (Ctrl+C на коммутаторе)
    }
    if (ev.ctrlKey && ev.shiftKey && k === 'c') {
      if (term.hasSelection()) { navigator.clipboard.writeText(term.getSelection()).catch(() => {}); term.clearSelection(); }
      return false;
    }
    if (ev.ctrlKey && k === 'tab') {
      cycleTab(ev.shiftKey ? -1 : 1);
      return false;
    }
    if (ev.altKey && ev.key === 'Enter') {
      toggleFullscreen();
      return false;
    }
    return true;
  });

  // Правый клик в стиле Tera Term: есть выделение -> копировать, иначе -> вставить
  hostDiv.addEventListener('contextmenu', (ev) => {
    ev.preventDefault();
    if (term.hasSelection()) {
      navigator.clipboard.writeText(term.getSelection()).then(() => { term.clearSelection(); toast('Скопировано в буфер', 'info', 1200); });
    } else {
      pasteFromClipboard(sid, ev.clientX, ev.clientY);
    }
  });
  hostDiv.addEventListener('mousedown', (ev) => { if (ev.button === 1) { ev.preventDefault(); } });
  hostDiv.addEventListener('auxclick', (ev) => {
    if (ev.button === 1) {
      ev.preventDefault();
      pasteFromClipboard(sid, ev.clientX, ev.clientY);
    }
  });

  const sObj = { term, fit, meta, pane, tab, state: meta.state || 'connecting', detail: meta.detail || '' };
  state.sessions.set(sid, sObj);
  activateTab(sid);
  refreshActiveCount();
  requestAnimationFrame(() => doFit(sid));
  term.write(`\x1b[90mSwitchTerm: подключение к ${meta.protocol.toUpperCase()} ${meta.host}:${meta.port}...\x1b[0m\r\n`);
}

async function pasteFromClipboard(sid, x, y) {
  try {
    // Нативный путь Windows: без браузерных окон разрешения и проверок фокуса окна
    const r = await apiCall('read_clipboard_text');
    if (r && r.ok) {
      if (r.text) pasteTextToSession(sid, r.text);
      else toast('Буфер обмена пуст', 'info', 1600);
      return;
    }
  } catch (e) {}
  try {
    if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error('no clipboard api');
    const t = await navigator.clipboard.readText();
    if (t) pasteTextToSession(sid, t);
    else toast('Буфер обмена пуст', 'info', 1600);
  } catch (e) {
    if (x != null && y != null) showTermCtxMenu(x, y, sid);
    toast('Нажмите Ctrl+V в терминале — вставка сработает сразу', 'info', 3200);
  }
}

function pasteTextToSession(sid, text) {
  if (!text) return;
  const s = state.sessions.get(sid);
  if (!s) { toast('Сессия закрыта — вставлять некуда', 'warn', 2000); return; }
  const normalized = String(text).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const lines = normalized.split('\n');
  const nonEmpty = lines.filter((l) => l.trim().length > 0).length;

  // Одна строка (без блока команд) — вставляем мгновенно и без лишних окон, как в обычном терминале
  if (nonEmpty <= 1 && lines.filter((l) => l !== '').length <= 2) {
    apiCall('send_input', sid, text, false);
    s.term.focus();
    return;
  }

  const preview = lines.slice(0, 10).map((l) => esc(l)).join('<br>');
  const delay = state.settings.paste_delay_ms ?? 5;
  openModal({
    title: `Вставка многострочного текста (${nonEmpty} стр.)`,
    bodyHtml: `
      <div style="line-height:1.45;color:#cbd5e1;margin-bottom:10px;font-size:13px">
        Это встроенное окно SwitchTerm (не сайт). Программа отправит строки коммутатору с паузой <b>${delay} мс</b>, чтобы он не потерял символы.
      </div>
      <div class="paste-preview">${preview}${lines.length > 10 ? '<br>…' : ''}</div>`,
    buttons: [
      { label: 'Отмена', action: closeModal },
      { label: 'Вставить без Enter в конце', action: () => {
          closeModal();
          apiCall('send_input', sid, normalized.replace(/\n+$/, ''), true);
          s.term.focus();
      } },
      { label: 'Вставить и выполнить', cls: 'btn-primary', action: () => {
          closeModal();
          const payload = normalized.endsWith('\n') ? normalized : normalized + '\n';
          apiCall('send_input', sid, payload, true);
          s.term.focus();
      } },
    ],
  });
}

async function retryAutologin(sid) {
  await persistCreds();
  const c = currentCreds();
  const r = await apiCall('retry_autologin', sid, { login: c.login, password: c.password });
  if (r && r.ok) toast('Повторная отправка логина/пароля…', 'info', 1800);
  else toast((r && r.error) || 'Не удалось повторить вход', 'error');
  const s = state.sessions.get(sid);
  if (s) s.term.focus();
}

function showTermCtxMenu(x, y, sid) {
  const s = state.sessions.get(sid);
  if (!s) return;
  showCtxMenu(x, y, [
    { label: 'Переподключить', action: () => reconnectTab(sid) },
    { label: 'Повторить автовход (логин/пароль)', action: () => retryAutologin(sid) },
    { label: 'Вставить из буфера (Ctrl+V)', action: () => pasteFromClipboard(sid) },
    { label: 'Выделить всё', action: () => { s.term.selectAll(); s.term.focus(); } },
    { label: 'Копировать всё', action: async () => {
      s.term.selectAll(); const t = s.term.getSelection(); s.term.clearSelection();
      await navigator.clipboard.writeText(t).catch(() => {}); toast(`Скопировано: ${t.length} символов`, 'success', 1800);
    } },
    { label: 'Очистить терминал', action: () => s.term.clear() },
    { label: `Backspace: сейчас ${(s.meta.backspace || 'del').toUpperCase()} — переключить`, action: async () => {
      const next = s.meta.backspace === 'bs' ? 'del' : 'bs';
      const r = await apiCall('set_backspace', sid, next);
      if (r && r.ok) { s.meta.backspace = r.backspace; updateStatusBar(); toast(`Backspace: ${r.backspace.toUpperCase()}`, 'success', 1800); }
    } },
    { label: 'Копировать IP', action: () => navigator.clipboard.writeText(s.meta.host) },
    { label: 'Закрыть сессию', action: () => closeSessionTab(sid) },
  ]);
}

function doFit(sid) {
  const s = state.sessions.get(sid);
  if (!s || !s.pane.classList.contains('active')) return;
  try {
    s.fit.fit();
    const dims = { cols: s.term.cols, rows: s.term.rows };
    apiCall('resize', sid, dims.cols, dims.rows).catch(() => {});
  } catch (e) {}
}

function activateTab(sid) {
  state.activeSid = sid;
  for (const [k, s] of state.sessions) {
    const active = k === sid;
    s.tab.classList.toggle('active', active);
    s.pane.classList.toggle('active', active);
  }
  updateStatusBar();
  renderQuickCommands();
  const s = state.sessions.get(sid);
  if (s) {
    requestAnimationFrame(() => {
      doFit(sid);
      s.term.focus();
    });
  }
}

function updateStatusBar() {
  const s = state.sessions.get(state.activeSid);
  if (!s) {
    $('stStatus').textContent = 'Готово';
    $('stTarget').textContent = '';
    $('stDot').className = 'st-dot';
    return;
  }
  $('stStatus').textContent = s.detail || s.state;
  $('stTarget').textContent = (s.detail && s.detail.includes(s.meta.host)) ? '' : `${s.meta.protocol.toUpperCase()} ${s.meta.host}:${s.meta.port}`;
  $('stDot').className = 'st-dot ' + s.state;
  $('stBackspace').value = s.meta.backspace || 'del';
}

function updateSessionState(sid, st, detail) {
  const s = state.sessions.get(sid);
  if (!s) return;
  s.state = st; s.detail = detail;
  s.tab.classList.remove('state-connecting', 'state-connected', 'state-closed', 'state-error');
  s.tab.classList.add('state-' + st);
  s.tab.title = `${s.meta.name} (${s.meta.host}:${s.meta.port})\n${detail}`;
  if (sid === state.activeSid) updateStatusBar();
  if (st === 'error') toast(`${s.meta.name}: ${detail}`, 'error', 6500);
  refreshActiveCount();
}

function refreshActiveCount() {
  let n = 0;
  for (const s of state.sessions.values()) if (s.state === 'connected' || s.state === 'connecting') n++;
  $('statActive').textContent = `${n} активных`;
}

function closeSessionTab(sid) {
  const s = state.sessions.get(sid);
  if (!s) return;
  if (state.settings.confirm_close_active && (s.state === 'connected' || s.state === 'connecting')) {
    openConfirm('Закрыть активную сессию?', `Закрыть соединение с ${s.meta.name} (${s.meta.host})?`, () => doCloseTab(sid));
    return;
  }
  doCloseTab(sid);
}

function doCloseTab(sid) {
  const s = state.sessions.get(sid);
  if (!s) return;
  apiCall('close_session', sid).catch(() => {});
  try { s.term.dispose(); } catch (e) {}
  s.pane.remove();
  s.tab.remove();
  state.sessions.delete(sid);
  if (state.activeSid === sid) {
    const keys = [...state.sessions.keys()];
    if (keys.length) activateTab(keys[keys.length - 1]);
    else {
      state.activeSid = null;
      $('welcomeScreen').style.display = 'flex';
      updateStatusBar();
    }
  }
  refreshActiveCount();
}

function cycleTab(dir) {
  const keys = [...state.sessions.keys()];
  if (keys.length < 2) return;
  let idx = keys.indexOf(state.activeSid);
  idx = (idx + dir + keys.length) % keys.length;
  activateTab(keys[idx]);
}

function toggleFullscreen() {
  if (!document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => {});
  else document.exitFullscreen().catch(() => {});
}

// Поллинг вывода и статусов (последовательный: следующий вызов через setTimeout в конце)
async function pollLoop() {
  try {
    const res = await apiCall('poll');
    if (res) {
      const chunks = res.chunks || {};
      for (const [sid, arr] of Object.entries(chunks)) {
        const s = state.sessions.get(sid);
        if (!s) continue;
        for (const b64 of arr) {
          const bin = atob(b64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          s.term.write(bytes);
        }
      }
      const states = res.states || {};
      let liveChanged = false;
      // Если сессия исчезла на бэкенде (закрыта извне), не оставляем вкладку «вечно зелёной»
      const seenMiss = state._missCount || (state._missCount = {});
      for (const [sid, s] of state.sessions) {
        if (!Object.prototype.hasOwnProperty.call(states, sid)) {
          seenMiss[sid] = (seenMiss[sid] || 0) + 1;
          if (seenMiss[sid] >= 4 && (s.state === 'connected' || s.state === 'connecting')) {
            updateSessionState(sid, 'closed', 'Сессия закрыта');
            liveChanged = true;
          }
        } else seenMiss[sid] = 0;
      }
      for (const [sid, [st, detail]] of Object.entries(states)) {
        const s = state.sessions.get(sid);
        if (s && (s.state !== st || s.detail !== detail)) {
          const wasLive = s.state === 'connected' || s.state === 'connecting';
          updateSessionState(sid, st, detail);
          const nowLive = st === 'connected' || st === 'connecting';
          if (wasLive !== nowLive) liveChanged = true;
        }
      }
      if (liveChanged) renderTree();
    }
  } catch (e) {
    // соединение временно недоступно
  }
  setTimeout(pollLoop, 45);
}

// ---------------- Ping ----------------
async function runPing(ip) {
  toast(`Пинг ${ip}...`, 'info', 1800);
  const r = await apiCall('ping', ip);
  if (r.error) { toast('Ping ошибка: ' + r.error, 'error'); return; }
  openModal({
    title: `Ping ${ip}`,
    bodyHtml: `<div class="ping-out">${esc(r.output || 'Нет ответа')}</div>`,
    buttons: [{ label: 'Закрыть', cls: 'btn-primary', action: closeModal }],
  });
}

// ---------------- Modals ----------------
let modalOnMount = null;
function openModal({ title, bodyHtml, buttons = [], onMount = null, wide = false }) {
  $('modalBox').className = 'modal' + (wide ? ' modal-wide' : '');
  $('modalBox').innerHTML = `
    <div class="modal-head"><h3>${esc(title)}</h3><button class="modal-close" id="mCloseBtn">×</button></div>
    <div class="modal-body">${bodyHtml}</div>
    <div class="modal-foot" id="mFoot"></div>`;
  $('mCloseBtn').onclick = closeModal;
  const foot = $('mFoot');
  for (const b of buttons) {
    const btn = document.createElement('button');
    btn.className = 'btn ' + (b.cls || '');
    btn.textContent = b.label;
    btn.onclick = () => b.action();
    foot.appendChild(btn);
  }
  $('modalBackdrop').classList.remove('hidden');
  modalOnMount = onMount;
  if (onMount) onMount();
}

function closeModal() {
  $('modalBackdrop').classList.add('hidden');
  $('modalBox').innerHTML = '';
  modalOnMount = null;
}
$('modalBackdrop').addEventListener('mousedown', (e) => {
  if (e.target === $('modalBackdrop')) closeModal();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (!$('modalBackdrop').classList.contains('hidden')) closeModal();
    hideCtxMenu();
    $('exportMenu').classList.add('hidden');
  }
});

function openConfirm(title, text, onYes) {
  openModal({
    title,
    bodyHtml: `<div style="line-height:1.5;color:#cbd5e1">${esc(text)}</div>`,
    buttons: [
      { label: 'Отмена', action: closeModal },
      { label: 'Да, удалить / продолжить', cls: 'btn-danger', action: () => { closeModal(); onYes(); } },
    ],
  });
}

function groupSelectOptions(selectedId = null) {
  const groups = getGroupsFlat();
  let html = `<option value="">— Корень (верхний уровень) —</option>`;
  for (const g of groups) {
    html += `<option value="${g.id}" ${g.id === selectedId ? 'selected' : ''}>${esc(g.label)}</option>`;
  }
  html += `<option value="__new__">➕ Создать новую группу по пути...</option>`;
  return html;
}

function buildGroupPath(nodes, parts) {
  let cur = nodes;
  for (const p of parts) {
    let g = cur.find((n) => n.type === 'group' && n.name.toLowerCase() === p.toLowerCase());
    if (!g) {
      g = { id: uid(), type: 'group', name: p, children: [] };
      cur.push(g);
    }
    cur = g.children;
  }
  return cur;
}

function openSwitchModal(n, presetGroupId = null) {
  const isEdit = !!n;
  const found = isEdit ? findNode(n.id) : null;
  const curGroupId = presetGroupId || (found && found.parent ? found.parent.id : (state.selectedNodeId && findNode(state.selectedNodeId)?.node.type === 'group' ? state.selectedNodeId : ''));
  const curVendor = n?.vendor || '';
  const vendorOpts = [`<option value="" ${!curVendor ? 'selected' : ''}>Другой / не указан</option>`]
    .concat(VENDORS.map((v) => `<option value="${v}" ${curVendor === v ? 'selected' : ''}>${v}${v === 'D-Link' ? ' (Backspace BS авто)' : ''}</option>`));
  if (curVendor && !VENDORS.includes(curVendor)) vendorOpts.push(`<option value="${esc(curVendor)}" selected>${esc(curVendor)}</option>`);
  const curBs = n?.backspace || '';

  openModal({
    title: isEdit ? 'Редактировать коммутатор' : 'Новый коммутатор',
    bodyHtml: `
      <div class="form-row">
        <div class="form-field"><label>Название</label><input id="swName" placeholder="SW-176-01" value="${esc(n?.name || '')}"></div>
        <div class="form-field"><label>IP-адрес (можно IP:порт)</label><input id="swIp" placeholder="192.0.2.1" value="${esc(n?.ip || '')}" style="font-family:var(--mono)"></div>
        <div class="form-field full">
          <label>Группа / квартал (родительская папка, внутри которой будет коммутатор)</label>
          <select id="swGroup">${groupSelectOptions(curGroupId || '')}</select>
          <input id="swNewGroup" placeholder="Например: Район Центральный/Квартал 1 (создастся иерархия)" style="margin-top:6px;display:none">
        </div>
        <div class="form-field">
          <label>Вендор / модель</label>
          <select id="swVendor">${vendorOpts.join('')}</select>
        </div>
        <div class="form-field">
          <label>Backspace (стирание)</label>
          <select id="swBackspace">
            <option value="" ${curBs === '' ? 'selected' : ''}>Авто (BS для D-Link, иначе DEL)</option>
            <option value="bs" ${curBs === 'bs' ? 'selected' : ''}>BS (код 08) — D-Link</option>
            <option value="del" ${curBs === 'del' ? 'selected' : ''}>DEL (код 7F) — Cisco / Huawei / SNR</option>
          </select>
        </div>
        <div class="form-field">
          <label>Протокол</label>
          <select id="swProto">
            <option value="telnet" ${(n?.protocol || state.settings.default_protocol || 'telnet') === 'telnet' ? 'selected' : ''}>Telnet</option>
            <option value="ssh" ${n?.protocol === 'ssh' ? 'selected' : ''}>SSH</option>
          </select>
        </div>
        <div class="form-field">
          <label>Порт</label>
          <input id="swPort" type="number" value="${esc(n?.port || '')}" placeholder="${esc(state.settings.telnet_port || 23)}">
        </div>
        <div class="form-field">
          <label>Свой логин (необязательно)</label>
          <input id="swLogin" placeholder="пусто — общий сверху" autocomplete="off" value="${esc(n?.login || '')}">
        </div>
        <div class="form-field">
          <label>Свой пароль (необязательно)</label>
          <input id="swPass" type="password" placeholder="пусто — общий сверху" autocomplete="off" value="${esc(n?.password || '')}">
        </div>
        <div class="form-field full">
          <label>Комментарий / модель / стойка</label>
          <input id="swNotes" placeholder="DES-3200-28, стойка 2, юг" value="${esc(n?.notes || '')}">
        </div>
        <label class="checkbox-row">
          <input type="checkbox" id="swAutologin" ${n && n.autologin === false ? '' : 'checked'}> Автоввод логина и пароля
        </label>
        <label class="checkbox-row">
          <input type="checkbox" id="swStarred" ${n?.starred ? 'checked' : ''}> В избранное ★ (закрепить сверху)
        </label>
      </div>
      <div class="form-hint">Вложенность без ограничений: <b>Район → Квартал → Коммутатор</b> (или ещё глубже). Можно перетаскивать мышкой. Свои логин/пароль хранятся в зашифрованном виде (Windows DPAPI).</div>`,
    buttons: [
      ...(isEdit ? [{ label: 'Дублировать', action: () => {
        const vals = collectSwitchModal();
        if (!vals) return;
        const copy = { ...vals, id: uid(), name: (vals.name || vals.ip) + ' (копия)' };
        const list = getTargetListForModal();
        list.push(copy);
        closeModal();
        saveTree().then(renderTree);
      } }] : []),
      { label: 'Отмена', action: closeModal },
      { label: 'Сохранить', cls: 'btn-primary', action: () => saveSwitchModal(n, found, false) },
      { label: 'Сохранить и подключиться', cls: 'btn-primary', action: () => saveSwitchModal(n, found, true) },
    ],
    onMount: () => {
      const protoSel = $('swProto'), portInp = $('swPort');
      const setPort = () => { portInp.value = protoSel.value === 'ssh' ? state.settings.ssh_port : state.settings.telnet_port; };
      setPort();
      if (n?.port) portInp.value = n.port;
      protoSel.onchange = setPort;
      $('swGroup').onchange = () => { $('swNewGroup').style.display = $('swGroup').value === '__new__' ? 'block' : 'none'; };
      if (!isEdit) setTimeout(() => $('swIp').focus(), 50);
    },
  });

  function collectSwitchModal() {
    const ipRaw = $('swIp').value.trim();
    if (!ipRaw) { toast('Укажите IP-адрес', 'warn'); return null; }
    let ip = ipRaw, port = parseInt($('swPort').value, 10) || null;
    if (ipRaw.includes(':') && ipRaw.split(':').length === 2) {
      const [h, p] = ipRaw.split(':');
      if (/^\d+$/.test(p.trim())) { ip = h.trim(); if (!port) port = parseInt(p.trim(), 10); }
    }
    const vals = {
      id: n?.id || uid(),
      type: 'switch',
      name: $('swName').value.trim() || ip,
      ip,
      vendor: $('swVendor').value,
      backspace: $('swBackspace').value,
      starred: $('swStarred').checked,
      protocol: $('swProto').value,
      port: port || (protoSelIsSsh() ? state.settings.ssh_port : state.settings.telnet_port),
      login: $('swLogin').value.trim(),
      password: $('swPass').value,
      notes: $('swNotes').value.trim(),
      autologin: $('swAutologin').checked,
    };
    if (n?.starred && !vals.starred) { /* явно сняли */ }
    return vals;
  }
  function protoSelIsSsh() { return $('swProto').value === 'ssh'; }

  function getTargetListForModal() {
    let gId = $('swGroup').value;
    if (gId === '__new__') {
      const path = $('swNewGroup').value.split(/[\\/]+/).map((s) => s.trim()).filter(Boolean);
      return buildGroupPath(state.nodes, path);
    }
    if (!gId) return state.nodes;
    const target = findNode(gId);
    if (!target || target.node.type !== 'group') return state.nodes;
    return target.node.children || (target.node.children = []);
  }

  function saveSwitchModal(origNode, origFound, connectAfter) {
    const vals = collectSwitchModal();
    if (!vals) return;
    const targetList = getTargetListForModal();
    if (origFound) {
      if (origFound.list === targetList) {
        origFound.list[origFound.list.indexOf(origNode)] = vals;
      } else {
        const idx = origFound.list.indexOf(origNode);
        if (idx >= 0) origFound.list.splice(idx, 1);
        targetList.push(vals);
      }
    } else {
      targetList.push(vals);
    }
    closeModal();
    saveTree().then(() => {
      renderTree();
      if (connectAfter) connectToNode(vals);
    });
  }
}

function openGroupModal(n, presetParentId = null) {
  const isEdit = !!n;
  const found = isEdit ? findNode(n.id) : null;
  const curParentId = isEdit ? (found.parent ? found.parent.id : '') : (presetParentId || '');

  openModal({
    title: isEdit ? 'Группа' : 'Новая группа',
    bodyHtml: `
      <div class="form-field"><label>Название группы</label><input id="grpName" placeholder="Район Центральный" value="${esc(n?.name || '')}"></div>
      <div class="form-field"><label>Родительская группа</label><select id="grpParent">${groupSelectOptions(curParentId)}</select>
        <input id="grpNewParent" placeholder="Путь новой группы, например: Город/Район" style="margin-top:6px;display:none">
      </div>`,
    buttons: [
      ...(isEdit ? [{ label: 'Удалить группу', cls: 'btn-danger', action: () => { closeModal(); confirmDeleteGroup(n); } }] : []),
      { label: 'Отмена', action: closeModal },
      { label: 'Сохранить', cls: 'btn-primary', action: () => {
        const name = $('grpName').value.trim();
        if (!name) { toast('Введите название группы', 'warn'); return; }
        let parentId = $('grpParent').value;
        let targetList;
        if (parentId === '__new__') {
          const parts = $('grpNewParent').value.split(/[\\/]+/).map((s) => s.trim()).filter(Boolean);
          if (isEdit && parts.includes(name)) { /* норм */ }
          targetList = buildGroupPath(state.nodes, parts);
        } else if (!parentId) {
          targetList = state.nodes;
        } else {
          const t = findNode(parentId);
          if (t && (t.node === n || (isEdit && isDescendant(n, parentId)))) {
            toast('Нельзя переместить группу внутрь самой себя', 'warn'); return;
          }
          targetList = t ? t.node.children : state.nodes;
        }
        if (isEdit) {
          n.name = name;
          if (found.list !== targetList) {
            found.list.splice(found.list.indexOf(n), 1);
            targetList.push(n);
          }
        } else {
          targetList.push({ id: uid(), type: 'group', name, children: [] });
        }
        saveExpanded();
        closeModal();
        saveTree().then(renderTree);
      } },
    ],
    onMount: () => {
      $('grpParent').onchange = () => { $('grpNewParent').style.display = $('grpParent').value === '__new__' ? 'block' : 'none'; };
      setTimeout(() => $('grpName').focus(), 50);
    },
  });
}

function confirmDeleteSwitch(n) {
  openConfirm('Удалить коммутатор?', `Удалить «${n.name}» (${n.ip}) из списка? Открытые сессии при этом не закроются.`, async () => {
    const f = findNode(n.id);
    if (f) { f.list.splice(f.list.indexOf(n), 1); await saveTree(); renderTree(); }
  });
}
function confirmDeleteGroup(n) {
  openConfirm('Удалить группу?', `Группа «${n.name}» будет удалена вместе со всеми вложенными группами и коммутаторами (${countSwitches(n)} шт.).`, async () => {
    const f = findNode(n.id);
    if (f) { f.list.splice(f.list.indexOf(n), 1); await saveTree(); renderTree(); }
  });
}

// ---------------- Import / Export ----------------
function startImportFlow() {
  $('importFileInput').value = '';
  $('importFileInput').click();
}

$('importFileInput').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  const b64 = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(',')[1]);
    r.onerror = reject;
    r.readAsDataURL(file);
  });

  openModal({
    title: `Импорт: ${file.name}`,
    bodyHtml: `
      <div class="radio-row">
        <label><input type="radio" name="impMode" value="merge" checked> Добавить к текущим (дубли по IP обновятся)</label>
        <label><input type="radio" name="impMode" value="replace"> Заменить всё дерево</label>
      </div>
      <div class="form-field">
        <label>Куда складывать строки БЕЗ колонки «Путь» / «Группа»</label>
        <select id="impTargetGroup">${groupSelectOptions('')}</select>
      </div>
      <div class="form-hint">
        Поддерживаются форматы <b>CSV</b> (разделитель «;» или «,», кодировка UTF-8 или Windows-1251 — как сохраняет Excel), <b>Excel .xlsx</b> и полный бэкап <b>JSON</b>.<br>
        Колонка <b>Путь</b> задаёт иерархию через слэш: <code>Район/176 квартал</code> (например <code>Район Центральный/Северный район/176 квартал</code>).<br>
        Либо используйте колонки <code>Район</code> / <code>Группа</code> и <code>Квартал</code> / <code>Подгруппа</code>. Колонка <b>Вендор</b> (Huawei, Cisco, SNR, D-Link, BDCOM, TP-Link) включает нужный Backspace и быстрые команды. Пустые логин/пароль в коммутаторе означают общие сверху.
      </div>`,
    buttons: [
      { label: 'Скачать шаблон CSV', action: downloadCsvTemplate },
      { label: 'Отмена', action: closeModal },
      { label: 'Импортировать', cls: 'btn-primary', action: async () => {
        const mode = document.querySelector('input[name="impMode"]:checked').value;
        let targetGroupId = $('impTargetGroup').value;
        if (targetGroupId === '__new__') {
          closeModal();
          toast('Для новой группы сначала создайте её кнопкой «+ Группа», затем выберите при импорте', 'warn');
          return;
        }
        const res = await apiCall('import_file', file.name, b64, mode, targetGroupId || null);
        closeModal();
        if (!res.ok) { toast(res.error || 'Ошибка импорта', 'error'); return; }
        state.nodes = res.nodes;
        // Развернуть верхние группы, чтобы было видно результат
        for (const n of state.nodes) if (n.type === 'group') state.expanded.add(n.id);
        saveExpanded();
        renderTree();
        toast(res.message || 'Импорт выполнен', 'success', 6000);
        if (res.errors && res.errors.length) {
          openModal({
            title: 'Импорт завершён с замечаниями',
            bodyHtml: `<div class="form-hint">Ошибки:<br>${esc(res.errors.join('\n'))}</div>`,
            buttons: [{ label: 'ОК', cls: 'btn-primary', action: closeModal }],
          });
        }
      } },
    ],
  });
});

async function downloadExport(fmt) {
  const res = await apiCall('export_data', fmt);
  if (!res.ok) { toast('Ошибка экспорта', 'error'); return; }
  if (bridgeMode === 'pywebview') {
    const r = await apiCall('save_to_disk', res.filename, res.base64);
    if (r && r.ok) toast('Сохранено:\n' + r.path, 'success');
    else if (r && !r.cancelled) toast('Не удалось сохранить файл', 'error');
  } else {
    const bin = atob(res.base64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const blob = new Blob([bytes]);
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = res.filename; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    toast('Файл скачан: ' + res.filename, 'success');
  }
}

async function downloadCsvTemplate() {
  const res = await apiCall('import_template');
  if (!res.ok) return;
  if (bridgeMode === 'pywebview') {
    const r = await apiCall('save_to_disk', res.filename, res.base64);
    if (r && r.ok) toast('Шаблон сохранён:\n' + r.path, 'success');
  } else {
    const bin = atob(res.base64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([bytes], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url; a.download = res.filename; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }
}

// ---------------- Quick commands ----------------
function getQuickCommandSets() {
  const saved = state.settings.quick_command_sets;
  const out = {};
  for (const [k, v] of Object.entries(VENDOR_DEFAULT_SETS)) out[k] = Array.isArray(v) ? [...v] : [];
  if (saved && typeof saved === 'object') {
    for (const [k, v] of Object.entries(saved)) {
      if (Array.isArray(v)) out[k] = v;
    }
  } else if (Array.isArray(state.settings.quick_commands)) {
    out.common = state.settings.quick_commands;
  }
  return out;
}

function activeQcVendor() {
  const sel = $('qcVendorSelect') ? $('qcVendorSelect').value : 'auto';
  if (sel && sel !== 'auto') return sel;
  return state.sessions.get(state.activeSid)?.meta?.vendor || '';
}

function setQcSidebarOpen(openFlag) {
  localStorage.setItem('st_qc_sidebar_open', openFlag ? '1' : '0');
  $('qcSidebar').style.display = openFlag ? 'flex' : 'none';
  $('qcSplitter').style.display = openFlag ? 'block' : 'none';
  $('toggleQcPanelBtn').classList.toggle('btn-primary', openFlag);
  state.lastQcKey = '';
  renderQuickCommands();
  setTimeout(() => doFit(state.activeSid), 60);
}

function renderQuickCommands() {
  const sel = $('qcVendorSelect');
  if (!sel) return;
  const curVal = sel.value || localStorage.getItem('st_qc_mode') || 'auto';
  const optsHtml = [`<option value="auto">Авто: по вендору</option>`, `<option value="common">Общие</option>`]
    .concat(VENDORS.map((v) => `<option value="${v}">${v}</option>`)).join('');
  if (sel.dataset.built !== '1') { sel.innerHTML = optsHtml; sel.dataset.built = '1'; }
  sel.value = curVal;
  if (sel.selectedIndex < 0) sel.value = 'auto';

  const mode = sel.value;
  const vendor = activeQcVendor();
  const sets = getQuickCommandSets();
  const key = `${mode}|${vendor}|${JSON.stringify(sets)}`;
  if (state.lastQcKey === key) return;
  state.lastQcKey = key;

  const hint = $('qcActiveHint');
  if (hint) hint.textContent = mode === 'auto'
    ? (vendor ? `Набор команд: ${vendor} (авто)` : 'Набор команд: общие')
    : `Набор команд: ${mode === 'common' ? 'Общие' : mode}`;

  const box = $('qcButtons');
  box.innerHTML = '';
  const addGroupLabel = (txt) => {
    const d = document.createElement('div');
    d.className = 'qc-group-label';
    d.textContent = txt;
    box.appendChild(d);
  };
  const addBtn = (cmd, isVendor, extraTitle) => {
    if (!cmd || !cmd.trim()) return;
    const b = document.createElement('button');
    b.className = 'qc-btn' + (isVendor ? ' qc-vendor' : '');
    b.textContent = cmd;
    b.title = (extraTitle ? extraTitle + '\n' : '') + 'Клик — отправить в активную сессию: ' + cmd;
    b.onclick = () => {
      if (!state.activeSid) { toast('Сначала подключитесь к коммутатору', 'warn', 2000); return; }
      apiCall('send_input', state.activeSid, cmd + '\r');
      const s = state.sessions.get(state.activeSid);
      if (s) s.term.focus();
    };
    box.appendChild(b);
  };

  const seen = new Set();
  const vendorList = (vendor && vendor !== 'common' && sets[vendor]) ? sets[vendor].filter((c) => c && c.trim()) : [];
  if (vendorList.length) {
    addGroupLabel(`Команды ${vendor}`);
    for (const c of vendorList) { addBtn(c, true, `Быстрые команды: ${vendor}`); seen.add(c.trim()); }
  }
  const commonList = (sets.common || []).filter((c) => c && c.trim() && (!vendor || !seen.has(c.trim())));
  if (commonList.length) {
    addGroupLabel('Общие');
    for (const c of commonList) addBtn(c, false, 'Общие команды');
  }
  if (!box.querySelector('.qc-btn')) {
    box.innerHTML = `<span style="font-size:11.5px;color:#94a3b8;line-height:1.4">Список пуст — нажмите ✎ вверху, чтобы добавить свои команды</span>`;
  }
}

function openQuickCmdEditor() {
  const draft = getQuickCommandSets();
  const opts = [{ k: 'common', label: 'Общие (показываются всем или в режиме «Общие»)' }]
    .concat(VENDORS.map((v) => ({ k: v, label: `Быстрые команды: ${v}` })));
  let curKey = 'common';
  openModal({
    title: 'Быстрые команды — по моделям (вендорам)',
    bodyHtml: `
      <div class="form-field">
        <label>Набор команд</label>
        <select id="qcSetSelect">${opts.map((o) => `<option value="${o.k}">${esc(o.label)}</option>`).join('')}</select>
      </div>
      <div class="form-field">
        <label>Одна команда на строку. В режиме «Авто» кнопки подставляются по вендору активного коммутатора + общие команды.</label>
        <textarea id="qcTextarea" rows="11" spellcheck="false">${esc((draft.common || []).join('\n'))}</textarea>
      </div>
      <div class="form-hint">Пример для D-Link: <code>disable clipaging</code>, <code>show switch</code>, <code>show fdb</code>. Для Huawei: <code>display current-configuration</code>, <code>screen-length 0 temporary</code>.</div>`,
    buttons: [
      { label: 'Сбросить набор к стандартному', action: () => {
        draft[curKey] = [...(VENDOR_DEFAULT_SETS[curKey] || [])];
        $('qcTextarea').value = draft[curKey].join('\n');
        toast('Набор сброшен в окне редактирования — нажмите «Сохранить» для применения', 'info', 3500);
      } },
      { label: 'Отмена', action: closeModal },
      { label: 'Сохранить все наборы', cls: 'btn-primary', action: async () => {
        draft[curKey] = $('qcTextarea').value.split('\n').map((s) => s.trim()).filter(Boolean);
        state.settings.quick_command_sets = draft;
        state.settings.quick_commands = [...(draft.common || [])];
        await apiCall('save_settings', state.settings, null);
        state.lastQcKey = '';
        renderQuickCommands();
        closeModal();
        toast('Наборы быстрых команд сохранены', 'success', 2200);
      } },
    ],
    onMount: () => {
      $('qcSetSelect').onchange = () => {
        draft[curKey] = $('qcTextarea').value.split('\n').map((s) => s.trim()).filter(Boolean);
        curKey = $('qcSetSelect').value;
        $('qcTextarea').value = (draft[curKey] || []).join('\n');
      };
    },
  });
}

// ---------------- Settings ----------------
function openSettingsModal() {
  const s = state.settings;
  const presets = [
    { name: 'Тёмная (по умолч.)', bg: '#0c1017', fg: '#e2e8f0' },
    { name: 'Чёрная', bg: '#000000', fg: '#e5e5e5' },
    { name: 'Синяя Tera Term', bg: '#001844', fg: '#ffffff' },
    { name: 'Тёмно-зелёная', bg: '#071b12', fg: '#d1fae5' },
    { name: 'Светлая', bg: '#ffffff', fg: '#1e293b' },
  ];
  let bgDraftUrl = termBgDataUrl || null;
  let bgDraftDirty = false;
  const dimInitPct = Math.round(termDimAlpha() * 100);
  openModal({
    title: 'Настройки SwitchTerm',
    wide: true,
    bodyHtml: `
      <div class="form-row">
        <div class="form-field"><label>Telnet порт по умолчанию</label><input type="number" id="setTelnetPort" value="${esc(s.telnet_port)}"></div>
        <div class="form-field"><label>SSH порт по умолчанию</label><input type="number" id="setSshPort" value="${esc(s.ssh_port)}"></div>
        <div class="form-field"><label>Размер шрифта терминала</label><input type="number" id="setFontSize" min="9" max="30" step="1" value="${esc(s.font_size)}"></div>
        <div class="form-field">
          <label>Шрифт терминала</label>
          <input id="setFontFamily" list="termFontList" value="${esc(s.font_family)}">
          <datalist id="termFontList">
            <option value="'Fira Code Retina', 'Fira Code', Consolas, monospace"></option>
            <option value="'Fira Code', Consolas, monospace"></option>
            <option value="Consolas, monospace"></option>
            <option value="Cascadia Mono, Consolas, monospace"></option>
            <option value="Lucida Console, monospace"></option>
          </datalist>
        </div>
        <div class="form-field">
          <label>Кодировка (для новых подключений)</label>
          <select id="setEncoding">
            <option value="utf-8" ${s.encoding === 'utf-8' ? 'selected' : ''}>UTF-8</option>
            <option value="cp1251" ${s.encoding === 'cp1251' ? 'selected' : ''}>CP1251</option>
            <option value="cp866" ${s.encoding === 'cp866' ? 'selected' : ''}>CP866 (DOS-русский)</option>
          </select>
        </div>
        <div class="form-field">
          <label>Backspace по умолчанию (если не выбран вендор/свой)</label>
          <select id="setBsDefault">
            <option value="del" ${(s.backspace_default || 'del') === 'del' ? 'selected' : ''}>DEL (код 7F) — стандарт</option>
            <option value="bs" ${s.backspace_default === 'bs' ? 'selected' : ''}>BS (код 08) — D-Link стиль</option>
          </select>
        </div>
        <div class="form-field full">
          <label>Медленная вставка (мс между строками) — защита от потери символов при вставке больших конфигов</label>
          <input type="number" id="setPasteDelay" value="${esc(s.paste_delay_ms)}" min="0" max="200">
        </div>
      </div>
      <div class="form-field" style="border:1px solid var(--border);border-radius:8px;padding:12px">
        <label>Оформление окна терминала (меняется сразу во всех открытых вкладках)</label>
        <div class="preset-row">
          <button type="button" class="btn btn-xs btn-primary" id="applyTtStyleBtn" title="Прочитать ваш TERATERM.INI и ImageFile.INI и сразу применить фон, шрифт и цвета">★ Загрузить мой стиль из Tera Term</button>
          ${presets.map((p, i) => `<button type="button" class="preset-chip" data-preset="${i}" style="background:${p.bg};color:${p.fg}">${p.name}</button>`).join('')}
        </div>
        <div class="color-row">
          <label style="font-size:12px;color:#94a3b8">Цвет фона (если без картинки):</label>
          <input type="color" id="termBgColor" value="${esc(s.term_bg_color || '#0c1017')}">
          <label style="font-size:12px;color:#94a3b8;margin-left:12px">Цвет текста:</label>
          <input type="color" id="termFgColor" value="${esc(s.term_fg_color || '#e2e8f0')}">
        </div>
        <div style="border-top:1px dashed var(--border);padding-top:10px;display:flex;flex-direction:column;gap:8px">
          <label style="font-size:12.5px;color:#cbd5e1">Фоновая картинка:</label>
          <div class="preset-row" style="align-items:center">
            <button type="button" class="btn btn-sm btn-primary" id="loadBgBtn">Загрузить картинку...</button>
            <button type="button" class="btn btn-sm" id="clearBgBtn">Убрать картинку</button>
            <span id="bgImageStatus" style="font-size:12px;color:#94a3b8">${bgDraftUrl ? 'Картинка выбрана' : 'Картинка не выбрана (обычный цвет фона)'}</span>
            <input type="file" id="bgFileInput" accept="image/png,image/jpeg,image/webp,image/bmp" style="display:none">
          </div>
          <div class="range-row">
            <label style="font-size:12px;color:#94a3b8;white-space:nowrap">Затемнение картинки: <b id="bgDimLabel">${dimInitPct}%</b></label>
            <input type="range" id="bgDimRange" min="0" max="85" value="${dimInitPct}">
          </div>
          <label class="checkbox-row" style="font-size:12.5px">
            <input type="checkbox" id="bgSidebarChk" ${s.term_bg_sidebar ? 'checked' : ''}> Показывать эту же картинку (приглушённо) на фоне боковой панели слева
          </label>
        </div>
        <div class="term-preview-box" id="termPreviewBox" style="background-color:${esc(s.term_bg_color || '#0c1017')};color:${esc(s.term_fg_color || '#e2e8f0')};min-height:105px">
          Username: admin<br>
          Switch-D-Link# show running-config<br>
          &gt; Enable Admin Status : Enabled<br>
          <span style="color:#4ade80">● Port 1 Link Up</span>&nbsp; <span style="color:#f87171">● Port 2 Link Down</span>
        </div>
      </div>
      <div class="form-field" style="border:1px solid var(--border);border-radius:8px;padding:12px">
        <label>Боковая панель (список коммутаторов слева)</label>
        <div class="form-row">
          <div class="form-field">
            <label>Шрифт боковой панели</label>
            <input id="sbFontFamily" list="sbFontList" value="${esc(s.sidebar_font_family || "'Fira Code', 'Fira Code Retina', Consolas, monospace")}">
            <datalist id="sbFontList">
              <option value="'Fira Code', 'Fira Code Retina', Consolas, monospace"></option>
              <option value="'Fira Code Retina', 'Fira Code', Consolas, monospace"></option>
              <option value="'Segoe UI', sans-serif"></option>
              <option value="Consolas, monospace"></option>
              <option value="Tahoma, sans-serif"></option>
            </datalist>
          </div>
          <div class="form-field"><label>Размер шрифта боковой панели</label><input type="number" id="sbFontSize" min="10" max="20" step="0.5" value="${esc(s.sidebar_font_size || 12.5)}"></div>
        </div>
        <div class="color-row" style="margin-top:10px">
          <label style="font-size:12px;color:#94a3b8">Названия:</label>
          <input type="color" id="sbFgColor" value="${esc(s.sidebar_fg_color || '#e8eff8')}">
          <label style="font-size:12px;color:#94a3b8;margin-left:10px">IP и вторичный:</label>
          <input type="color" id="sbMutedColor" value="${esc(s.sidebar_muted_color || '#7f94ae')}">
          <label style="font-size:12px;color:#94a3b8;margin-left:10px">Фон без картинки:</label>
          <input type="color" id="sbBgColor" value="${esc(s.sidebar_bg_color || '#0c1624')}">
        </div>
        <div class="sb-preview-row" id="sbPreviewRow" style="margin-top:8px;background-color:${esc(s.sidebar_bg_color || '#0c1624')}">
          <div class="sb-preview-item">
            <span class="sb-prev-group" style="font-weight:600">▾ Район Центральный</span>
            <span class="sb-prev-muted" style="font-size:11px">3</span>
          </div>
          <div class="sb-preview-item">
            <div>
              <div class="sb-prev-name">SW-176-01 DES-3200</div>
              <div class="sb-prev-ip">192.0.2.11</div>
            </div>
            <span style="font-size:11px"><span class="badge badge-vendor vendor-d-link">DL</span> <span style="color:#d89b2a">★</span></span>
          </div>
        </div>
      </div>
      <div class="form-field">
        <label>Автосортировка дерева (работает сама при добавлении и перетаскивании — лишние кнопки не нужны)</label>
        <select id="setSortMode">
          <option value="name" ${(s.sort_mode || 'name') === 'name' ? 'selected' : ''}>По имени и номеру (Квартал 2 раньше Квартал 10, папки сверху)</option>
          <option value="ip" ${s.sort_mode === 'ip' ? 'selected' : ''}>По IP-адресу</option>
          <option value="none" ${s.sort_mode === 'none' ? 'selected' : ''}>Ручной порядок (как перетащил)</option>
        </select>
      </div>
      <label class="checkbox-row"><input type="checkbox" id="setSingleClick" ${s.single_click_connect !== false ? 'checked' : ''}> Подключаться по одинарному клику на коммутатор (иначе — по двойному)</label>
      <label class="checkbox-row"><input type="checkbox" id="setLogging" ${s.logging_enabled !== false ? 'checked' : ''}> Записывать логи всех сессий в файлы (папка logs — можно проверить работу на коммутаторе задним числом)</label>
      <label class="checkbox-row"><input type="checkbox" id="setConfirmClose" ${s.confirm_close_active ? 'checked' : ''}> Спрашивать подтверждение при закрытии активного соединения</label>
      <div class="form-hint">
        Папка данных и логов: <code style="user-select:text">${esc(state.dataDir)}</code> (картинка фона хранится в подпапке <code>backgrounds</code>).<br>
        Полный экран — <b>Alt+Enter</b>. Переключение вкладок — <b>Ctrl+Tab</b>. Выделить всё — <b>Ctrl+Shift+A</b>. Поиск по дереву — <b>Ctrl+F</b>.
      </div>`,
    buttons: [
      { label: 'Открыть папку логов', action: () => apiCall('open_folder', null) },
      { label: 'Отмена', action: closeModal },
      { label: 'Сохранить', cls: 'btn-primary', action: async () => {
        if (bgDraftDirty) {
          if (bgDraftUrl) {
            const b64 = bgDraftUrl.split(',')[1] || '';
            const r = await apiCall('set_term_background', b64);
            if (!r || !r.ok) { toast('Не удалось сохранить картинку фона: ' + ((r && r.error) || ''), 'error'); return; }
            termBgDataUrl = bgDraftUrl;
          } else {
            await apiCall('clear_term_background');
            termBgDataUrl = '';
          }
        }
        const next = {
          ...s,
          telnet_port: parseInt($('setTelnetPort').value, 10) || 23,
          ssh_port: parseInt($('setSshPort').value, 10) || 22,
          font_size: Math.min(30, Math.max(9, parseFloat($('setFontSize').value) || 12)),
          font_family: $('setFontFamily').value.trim() || 'Consolas, monospace',
          encoding: $('setEncoding').value,
          backspace_default: $('setBsDefault').value,
          term_bg_color: $('termBgColor').value,
          term_fg_color: $('termFgColor').value,
          term_bg_image: termBgDataUrl ? (s.term_bg_image || 'term_bg.jpg') : '',
          term_bg_dim: (parseInt($('bgDimRange').value, 10) || 0) / 100,
          term_bg_sidebar: $('bgSidebarChk').checked,
          sidebar_font_family: $('sbFontFamily').value.trim() || "'Fira Code', Consolas, monospace",
          sidebar_font_size: Math.min(20, Math.max(10, parseFloat($('sbFontSize').value) || 12.5)),
          sidebar_fg_color: $('sbFgColor').value,
          sidebar_muted_color: $('sbMutedColor').value,
          sidebar_bg_color: $('sbBgColor').value,
          paste_delay_ms: Math.max(0, parseInt($('setPasteDelay').value, 10) || 0),
          sort_mode: $('setSortMode').value,
          single_click_connect: $('setSingleClick').checked,
          logging_enabled: $('setLogging').checked,
          confirm_close_active: $('setConfirmClose').checked,
        };
        const res = await apiCall('save_settings', next, null);
        if (res.ok) state.settings = res.settings;
        applyFontToAll();
        applyThemeToAll();
        state.lastQcKey = '';
        renderQuickCommands();
        renderTree();
        closeModal();
        toast('Настройки сохранены', 'success', 2000);
      } },
    ],
    onMount: () => {
      const syncPreview = () => {
        const dim = (parseInt($('bgDimRange').value, 10) || 0) / 100;
        $('bgDimLabel').textContent = Math.round(dim * 100) + '%';
        const box = $('termPreviewBox');
        box.style.color = $('termFgColor').value;
        box.style.fontFamily = $('setFontFamily').value;
        box.style.fontSize = ($('setFontSize').value || 12) + 'px';
        box.style.backgroundImage = 'none';
        box.style.backgroundColor = $('termBgColor').value;
        if (bgDraftUrl) {
          box.style.backgroundImage = `linear-gradient(${hexToRgba('#000000', dim)}, ${hexToRgba('#000000', dim)}), url("${bgDraftUrl}")`;
          box.style.backgroundSize = 'cover';
          box.style.backgroundPosition = 'center';
        }

        const sbRow = $('sbPreviewRow');
        const ff = $('sbFontFamily').value.trim() || "'Fira Code', Consolas, monospace";
        const fsz = ($('sbFontSize').value || 12.5) + 'px';
        sbRow.style.backgroundImage = 'none';
        sbRow.style.backgroundColor = $('sbBgColor').value;
        if (bgDraftUrl && $('bgSidebarChk').checked) {
          sbRow.style.backgroundImage = `linear-gradient(rgba(8, 18, 32, 0.66), rgba(8, 18, 32, 0.66)), url("${bgDraftUrl}")`;
          sbRow.style.backgroundSize = 'cover';
        }
        const fg = $('sbFgColor').value, muted = $('sbMutedColor').value;
        sbRow.querySelector('.sb-prev-group').style.cssText = `font-family:${ff};font-size:${fsz};font-weight:600;color:${fg}`;
        sbRow.querySelector('.sb-prev-name').style.cssText = `font-family:${ff};font-size:${fsz};font-weight:500;color:${fg}`;
        sbRow.querySelector('.sb-prev-ip').style.cssText = `font-family:${ff};font-size:calc(${fsz} - 1.5px);color:${muted}`;
      };
      document.querySelectorAll('[data-preset]').forEach((btn) => {
        btn.onclick = () => {
          const p = presets[Number(btn.dataset.preset)];
          $('termBgColor').value = p.bg;
          $('termFgColor').value = p.fg;
          syncPreview();
        };
      });
      $('applyTtStyleBtn').onclick = async () => {
        const r = await apiCall('import_teraterm_style', null);
        if (!r || !r.ok) { toast((r && r.error) || 'Не удалось прочитать настройки Tera Term', 'error', 5000); return; }
        Object.assign(s, r.settings);
        termBgDataUrl = r.data_url || termBgDataUrl;
        bgDraftUrl = termBgDataUrl || null;
        bgDraftDirty = false;
        $('setFontFamily').value = s.font_family;
        $('setFontSize').value = s.font_size;
        $('termBgColor').value = s.term_bg_color;
        $('termFgColor').value = s.term_fg_color;
        $('bgDimRange').value = String(Math.round((s.term_bg_dim ?? 0.25) * 100));
        $('bgImageStatus').textContent = bgDraftUrl ? 'Фон загружен из Tera Term' : 'В Tera Term картинка не найдена';
        syncPreview();
        applyFontToAll();
        applyThemeToAll();
        renderTree();
        toast(r.message + ' (применено сразу; для картинки на боковой панели отметьте галочку и нажмите «Сохранить»)', 'success', 5000);
      };
      $('loadBgBtn').onclick = () => $('bgFileInput').click();
      $('bgFileInput').onchange = async (e) => {
        const f = e.target.files && e.target.files[0];
        if (!f) return;
        try {
          $('bgImageStatus').textContent = 'Обработка картинки...';
          const dataUrl = await fileToResizedJpegDataUrl(f);
          bgDraftUrl = dataUrl;
          bgDraftDirty = true;
          $('bgImageStatus').textContent = `Выбрана: ${f.name}`;
          syncPreview();
        } catch (err) {
          toast('Не удалось загрузить картинку: ' + (err.message || err), 'error');
          $('bgImageStatus').textContent = 'Ошибка загрузки файла';
        }
      };
      $('clearBgBtn').onclick = () => {
        bgDraftUrl = null;
        bgDraftDirty = true;
        $('bgFileInput').value = '';
        $('bgImageStatus').textContent = 'Картинка убрана (будет обычный цвет фона)';
        syncPreview();
      };
      ['termBgColor', 'termFgColor', 'setFontFamily', 'setFontSize', 'bgDimRange', 'bgSidebarChk',
       'sbFontFamily', 'sbFontSize', 'sbFgColor', 'sbMutedColor', 'sbBgColor'].forEach((id) => {
        $(id).oninput = syncPreview;
        $(id).onchange = syncPreview;
      });
      syncPreview();
    },
  });
}

function applyFontToAll() {
  for (const s of state.sessions.values()) {
    s.term.options.fontSize = state.settings.font_size || 12;
    s.term.options.fontFamily = state.settings.font_family || 'Consolas';
    if (state.activeSid === s.meta.sid) doFit(s.meta.sid);
  }
  $('fontSizeLabel').textContent = state.settings.font_size || 12;
  doFit(state.activeSid);
}

// ---------------- Init & Events ----------------
function bindUiEvents() {
  // Логин / пароль
  $('globalLogin').addEventListener('input', scheduleCredsSave);
  $('globalPassword').addEventListener('input', scheduleCredsSave);
  $('rememberPwd').addEventListener('change', persistCreds);
  $('globalLogin').addEventListener('change', persistCreds);
  $('globalPassword').addEventListener('change', persistCreds);
  $('togglePwdBtn').onclick = () => {
    const inp = $('globalPassword');
    inp.type = inp.type === 'password' ? 'text' : 'password';
  };
  $('defaultProtocol').addEventListener('change', async () => {
    state.settings.default_protocol = $('defaultProtocol').value;
    await apiCall('save_settings', state.settings, null);
  });

  // Быстрый вход
  const doQuick = () => quickConnect($('quickConnectInput').value);
  $('quickConnectBtn').onclick = doQuick;
  $('quickConnectInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') doQuick(); });

  // Импорт / экспорт
  $('importBtn').onclick = startImportFlow;
  $('welcomeImportBtn').onclick = startImportFlow;
  $('welcomeTemplateBtn').onclick = downloadCsvTemplate;
  $('exportBtn').onclick = (e) => { e.stopPropagation(); $('exportMenu').classList.toggle('hidden'); };
  document.querySelectorAll('#exportMenu [data-export]').forEach((el) => {
    el.onclick = () => { $('exportMenu').classList.add('hidden'); downloadExport(el.dataset.export); };
  });
  document.querySelector('#exportMenu [data-template]').onclick = () => { $('exportMenu').classList.add('hidden'); downloadCsvTemplate(); };
  $('settingsBtn').onclick = openSettingsModal;

  // Дерево
  $('addSwitchBtn').onclick = () => {
    const sel = state.selectedNodeId ? findNode(state.selectedNodeId) : null;
    const groupId = sel && sel.node.type === 'group' ? sel.node.id : (sel && sel.parent ? sel.parent.id : null);
    openSwitchModal(null, groupId);
  };
  $('addGroupBtn').onclick = () => {
    const sel = state.selectedNodeId ? findNode(state.selectedNodeId) : null;
    const groupId = sel && sel.node.type === 'group' ? sel.node.id : null;
    openGroupModal(null, groupId);
  };
  $('treeSearch').addEventListener('input', (e) => { state.filter = e.target.value; renderTree(); });
  $('treeSearch').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      const row = document.querySelector('#tree .tree-node-row');
      if (row && row.dataset.id) {
        const f = findNode(row.dataset.id);
        if (f && f.node.type === 'switch') {
          $('treeSearch').blur();
          connectToNode(f.node);
        }
      } else if (state.filter.trim()) {
        toast('По запросу коммутаторы не найдены', 'warn', 1800);
      }
    } else if (e.key === 'Escape') {
      $('treeSearch').value = ''; state.filter = ''; renderTree(); $('treeSearch').blur();
    }
  });
  $('clearSearchBtn').onclick = () => { $('treeSearch').value = ''; state.filter = ''; renderTree(); };
  $('checkTcpBtn').onclick = () => runTcpCheck(null);
  $('expandAllBtn').onclick = () => {
    walkNodes(state.nodes, (n) => { if (n.type === 'group') state.expanded.add(n.id); });
    saveExpanded(); renderTree();
  };
  $('collapseAllBtn').onclick = () => { state.expanded.clear(); saveExpanded(); renderTree(); };
  $('sidebar').addEventListener('contextmenu', (e) => {
    if (e.target.closest('.tree-group-row, .tree-node-row')) return;
    e.preventDefault();
    showCtxMenu(e.clientX, e.clientY, [
      { label: 'Добавить группу / район в корень', action: () => openGroupModal(null, null) },
      { label: 'Массово создать кварталы...', action: () => openBulkQuartersModal(null) },
      { label: 'Добавить коммутатор в корень', action: () => openSwitchModal(null, null) },
      'sep',
      { label: 'Импорт CSV / Excel', action: startImportFlow },
      { label: 'Проверить доступность всех (⚡)', action: () => runTcpCheck(null) },
      { label: 'Развернуть все группы', action: $('expandAllBtn').onclick },
    ]);
  });

  // Сессии
  $('stEncoding').addEventListener('change', async () => {
    state.settings.encoding = $('stEncoding').value;
    await apiCall('save_settings', state.settings, null);
    toast('Кодировка применится к новым подключениям', 'info', 2500);
  });
  $('stBackspace').addEventListener('change', async () => {
    const val = $('stBackspace').value;
    if (!state.activeSid) { toast('Сначала откройте сессию с коммутатором', 'warn', 1800); $('stBackspace').value = state.settings.backspace_default || 'del'; return; }
    const r = await apiCall('set_backspace', state.activeSid, val);
    const s = state.sessions.get(state.activeSid);
    if (r && r.ok && s) {
      s.meta.backspace = r.backspace;
      toast(`Backspace в активной сессии: ${r.backspace.toUpperCase()} — действует сразу`, 'success', 2200);
    }
  });
  $('selectAllBtn').onclick = selectAllActiveTerm;
  $('copyAllBtn').onclick = copyAllActiveTerm;
  $('clearTermBtn').onclick = () => {
    const s = state.sessions.get(state.activeSid);
    if (!s) { toast('Нет активной сессии', 'warn', 1500); return; }
    s.term.clear();
    s.term.focus();
  };
  $('qcVendorSelect').addEventListener('change', () => {
    localStorage.setItem('st_qc_mode', $('qcVendorSelect').value);
    state.lastQcKey = '';
    renderQuickCommands();
  });
  $('fontMinusBtn').onclick = () => { state.settings.font_size = Math.max(9, (state.settings.font_size || 14) - 1); applyFontToAll(); apiCall('save_settings', state.settings, null); };
  $('fontPlusBtn').onclick = () => { state.settings.font_size = Math.min(28, (state.settings.font_size || 14) + 1); applyFontToAll(); apiCall('save_settings', state.settings, null); };
  $('openLogsBtn').onclick = () => apiCall('open_folder', null);
  $('editQcBtn').onclick = openQuickCmdEditor;
  $('toggleQcPanelBtn').onclick = () => {
    setQcSidebarOpen(localStorage.getItem('st_qc_sidebar_open') === '0');
  };

  // Ресайз правой панели быстрых команд
  let qcDragging = false;
  $('qcSplitter').addEventListener('mousedown', (e) => { qcDragging = true; e.preventDefault(); document.body.style.cursor = 'col-resize'; });
  window.addEventListener('mousemove', (e) => {
    if (!qcDragging) return;
    const w = Math.min(480, Math.max(190, window.innerWidth - e.clientX));
    $('qcSidebar').style.width = w + 'px';
  });
  window.addEventListener('mouseup', () => {
    if (qcDragging) {
      qcDragging = false;
      document.body.style.cursor = '';
      localStorage.setItem('st_qc_w', $('qcSidebar').style.width);
      doFit(state.activeSid);
    }
  });

  // Ресайз сайдбара
  let dragging = false;
  $('sidebarSplitter').addEventListener('mousedown', (e) => { dragging = true; e.preventDefault(); document.body.style.cursor = 'col-resize'; });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const w = Math.min(650, Math.max(210, e.clientX));
    $('sidebar').style.width = w + 'px';
  });
  window.addEventListener('mouseup', () => {
    if (dragging) {
      dragging = false;
      document.body.style.cursor = '';
      localStorage.setItem('st_sidebar_w', $('sidebar').style.width);
      doFit(state.activeSid);
    }
  });

  const ro = new ResizeObserver(() => {
    clearTimeout(window.__fitTimer);
    window.__fitTimer = setTimeout(() => doFit(state.activeSid), 80);
  });
  ro.observe($('termArea'));

  window.addEventListener('beforeunload', () => { persistCreds(); });

  window.addEventListener('keydown', (e) => {
    if (e.ctrlKey && (e.key.toLowerCase() === 'f' || e.key.toLowerCase() === 'k')) {
      if (!$('modalBackdrop').classList.contains('hidden')) return;
      e.preventDefault();
      $('treeSearch').focus();
      $('treeSearch').select();
      return;
    }
    const tag = (document.activeElement?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (e.altKey && e.key === 'Enter') { e.preventDefault(); toggleFullscreen(); }
    if (e.ctrlKey && e.key.toLowerCase() === 't') { e.preventDefault(); $('treeSearch').focus(); }
  });
}

async function initApp() {
  await waitBridge();
  const st = await apiCall('get_state');
  state.settings = st.settings || {};
  state.nodes = st.nodes || [];
  state.dataDir = st.data_dir || '';
  state.logsDir = st.logs_dir || '';

  $('globalLogin').value = state.settings.login || '';
  $('globalPassword').value = st.password || '';
  $('rememberPwd').checked = !!state.settings.remember_password;
  $('defaultProtocol').value = state.settings.default_protocol || 'telnet';
  $('stEncoding').value = state.settings.encoding || 'utf-8';
  $('stBackspace').value = state.settings.backspace_default || 'del';
  $('fontSizeLabel').textContent = state.settings.font_size || 14;
  $('termArea').style.background = state.settings.term_bg_color || '#0c1017';
  await loadTermBgImage();

  const savedW = localStorage.getItem('st_sidebar_w');
  if (savedW) $('sidebar').style.width = savedW;
  const savedQcW = localStorage.getItem('st_qc_w');
  if (savedQcW) $('qcSidebar').style.width = savedQcW;

  if (!state.expandedInitialized) {
    for (const n of state.nodes) if (n.type === 'group') {
      state.expanded.add(n.id);
      for (const ch of (n.children || [])) if (ch.type === 'group') state.expanded.add(ch.id);
    }
    saveExpanded();
  }

  const qcOpen = localStorage.getItem('st_qc_sidebar_open') !== '0';
  $('qcSidebar').style.display = qcOpen ? 'flex' : 'none';
  $('qcSplitter').style.display = qcOpen ? 'block' : 'none';
  $('toggleQcPanelBtn').classList.toggle('btn-primary', qcOpen);

  applySidebarTheme();
  bindUiEvents();
  renderTree();
  renderQuickCommands();
  setTimeout(pollLoop, 200);
}

document.addEventListener('DOMContentLoaded', initApp);
