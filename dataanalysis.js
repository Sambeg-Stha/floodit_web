'use strict';

const COLORS = ['#ff2d2d', '#ffcc00', '#00e676', '#2d7dff', '#b14dff', '#00d5ff'];
const CLASS_SEPARATOR = ' | ';

const CLASSIFICATIONS = [
    {
        key: 'no board coverage',
        short: 'No coverage',
        color: '#8a8a8a',
        ink: '#000',
        description: 'The move did not flood any new cells.',
    },
    {
        key: 'boundary < 3',
        short: 'Boundary < 3',
        color: '#00d5ff',
        ink: '#000',
        description: 'Fewer than 3 frontier cells remain after the move.',
    },
    {
        key: 'flooding 1 or 2 cells',
        short: 'Flood 1–2',
        color: '#ffcc00',
        ink: '#000',
        description: 'The move flooded 1 or 2 new cells.',
    },
    {
        key: 'flooding more than 2 cells',
        short: 'Flood > 2',
        color: '#00e676',
        ink: '#000',
        description: 'The move flooded more than 2 new cells.',
    },
    {
        key: 'boundary > 3',
        short: 'Boundary > 3',
        color: '#2d7dff',
        ink: '#fff',
        description: 'More than 3 frontier cells remain after the move.',
    },
    {
        key: 'solving board',
        short: 'Solved',
        color: '#b14dff',
        ink: '#fff',
        description: 'The move flooded the entire board.',
    },
    {
        key: 'running out of moves',
        short: 'Out of moves',
        color: '#ff2d2d',
        ink: '#000',
        description: 'The move used the last remaining move without solving.',
    },
];

const CLASS_BY_KEY = new Map(CLASSIFICATIONS.map(item => [item.key, item]));

const sessionListEl = document.getElementById('session-list');
const dataListEl = document.getElementById('data-list');
const dataStatusEl = document.getElementById('data-status');
const classificationStatusEl = document.getElementById('classification-status');
const classificationSummaryEl = document.getElementById('classification-summary');
const classificationFilterEl = document.getElementById('classification-filter');

const modalEl = document.getElementById('step-modal');
const modalTitleEl = document.getElementById('modal-title');
const modalBoardEl = document.getElementById('modal-board');
const modalNextBoardEl = document.getElementById('modal-next-board');
const modalActionEl = document.getElementById('modal-action');
const modalClassificationEl = document.getElementById('modal-classification');
const modalMetaEl = document.getElementById('modal-meta');
const modalCloseBtn = document.getElementById('modal-close');
const modalPrevBtn = document.getElementById('modal-prev');
const modalNextBtn = document.getElementById('modal-next');

let selectedSession = null;
let allRows = [];
let currentRows = [];
let currentIndex = 0;
let lastTrigger = null;
let activeFilter = null;

async function fetchJSON(url){
    const res = await fetch(url);
    if(!res.ok)
        throw new Error(url + ' -> ' + res.status);
    return res.json();
}

function splitClassification(value){
    if(!value)
        return [];
    return String(value)
        .split(CLASS_SEPARATOR)
        .map(part => part.trim())
        .filter(Boolean);
}

function classMeta(key){
    return CLASS_BY_KEY.get(key) || {
        key,
        short: key,
        color: '#8a8a8a',
        ink: '#000',
        description: key,
    };
}

function createBadge(key, text){
    const meta = classMeta(key);
    const el = document.createElement('span');
    el.className = 'class-badge';
    el.textContent = text || meta.short;
    el.title = meta.description;
    el.style.setProperty('--badge-color', meta.color);
    el.style.color = meta.ink;
    return el;
}

function renderBadges(value){
    const labels = splitClassification(value);
    if(!labels.length)
        return null;

    const wrap = document.createElement('span');
    wrap.className = 'classification-badges';
    labels.forEach(label => wrap.appendChild(createBadge(label)));
    return wrap;
}

function formatTime(value){
    const n = Number(value);
    if(!Number.isFinite(n))
        return '—';
    if(n < 1000)
        return n + ' ms';
    return (n / 1000).toFixed(n % 1000 === 0 ? 1 : 2) + ' s';
}

function countClassifications(rows){
    const counts = new Map(CLASSIFICATIONS.map(item => [item.key, 0]));
    rows.forEach(row => {
        splitClassification(row.action_classification).forEach(label => {
            counts.set(label, (counts.get(label) || 0) + 1);
        });
    });
    return counts;
}

async function loadSessions(){
    try{
        const data = await fetchJSON('/api/sessions');
        renderSessions(data.sessions);
    }catch(err){
        console.error('failed to load sessions', err);
        sessionListEl.innerHTML = '<p class="empty">Could not load sessions.</p>';
    }
}

function renderSessions(sessions){
    sessionListEl.innerHTML = '';

    if(!sessions.length){
        sessionListEl.innerHTML = '<p class="empty">No session CSV files found.</p>';
        return;
    }

    sessions.forEach(meta => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'list-item';
        btn.dataset.sessionId = meta.session_id;

        const label = document.createElement('span');
        label.className = 'list-item-label';
        label.textContent = meta.session_id;

        const info = document.createElement('span');
        info.className = 'list-item-meta session-meta';

        const stats = document.createElement('span');
        const status = meta.status || (meta.was_solved ? 'solved' : 'not solved');
        stats.textContent = meta.steps + ' step' + (meta.steps === 1 ? '' : 's')
            + ' · ' + status;
        info.appendChild(stats);

        const counts = meta.classification_counts || {};
        const top = Object.entries(counts)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 3);
        if(top.length){
            const topWrap = document.createElement('span');
            topWrap.className = 'classification-badges';
            top.forEach(([key, count]) => {
                topWrap.appendChild(createBadge(key, classMeta(key).short + ' ' + count));
            });
            info.appendChild(topWrap);
        }

        btn.append(label, info);
        btn.addEventListener('click', () => selectSession(meta.session_id));
        sessionListEl.appendChild(btn);
    });
}

async function selectSession(sessionId){
    if(!modalEl.hidden)
        closeModal();

    selectedSession = sessionId;
    allRows = [];
    currentRows = [];
    activeFilter = null;

    document.querySelectorAll('#session-list .list-item').forEach(el => {
        el.classList.toggle('active', el.dataset.sessionId === sessionId);
    });

    dataStatusEl.textContent = 'Loading ' + sessionId + '…';
    dataListEl.innerHTML = '';
    classificationStatusEl.textContent = 'Loading ' + sessionId + '…';
    classificationSummaryEl.innerHTML = '';
    classificationFilterEl.innerHTML = '';

    try{
        const data = await fetchJSON('/api/sessions/' + encodeURIComponent(sessionId));
        allRows = data.rows || [];
        renderClassification();
        renderData();
    }catch(err){
        console.error('failed to load session', err);
        dataStatusEl.textContent = 'Could not load this session.';
        classificationStatusEl.textContent = 'Could not load this session.';
    }
}

function renderClassification(){
    classificationSummaryEl.innerHTML = '';
    classificationFilterEl.innerHTML = '';

    if(!allRows.length){
        classificationStatusEl.textContent = 'This session has no classified moves.';
        return;
    }

    const counts = countClassifications(allRows);
    const solvedRow = allRows.find(row => splitClassification(row.action_classification).includes('solving board'));

    classificationStatusEl.textContent = allRows.length + ' classified move'
        + (allRows.length === 1 ? '' : 's')
        + (solvedRow ? ' · solved on step ' + solvedRow.step : '');

    CLASSIFICATIONS.forEach(item => {
        const count = counts.get(item.key) || 0;
        const row = document.createElement('div');
        row.className = 'class-summary-row';

        const name = document.createElement('span');
        name.className = 'class-summary-name';
        name.textContent = item.short;
        name.title = item.description;

        const bar = document.createElement('span');
        bar.className = 'class-summary-bar';
        const fill = document.createElement('span');
        fill.className = 'class-summary-fill';
        fill.style.setProperty('--badge-color', item.color);
        fill.style.width = (count / allRows.length * 100) + '%';
        bar.appendChild(fill);

        const value = document.createElement('span');
        value.className = 'class-summary-count';
        value.textContent = String(count);

        row.append(name, bar, value);
        classificationSummaryEl.appendChild(row);
    });

    const allChip = document.createElement('button');
    allChip.type = 'button';
    allChip.className = 'filter-chip' + (activeFilter === null ? ' active' : '');
    allChip.textContent = 'All ' + allRows.length;
    allChip.addEventListener('click', () => setFilter(null));
    classificationFilterEl.appendChild(allChip);

    CLASSIFICATIONS.forEach(item => {
        const count = counts.get(item.key) || 0;
        if(!count)
            return;

        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'filter-chip' + (activeFilter === item.key ? ' active' : '');
        chip.textContent = item.short + ' ' + count;
        chip.title = item.description;
        chip.style.setProperty('--badge-color', item.color);
        chip.addEventListener('click', () => setFilter(item.key));
        classificationFilterEl.appendChild(chip);
    });
}

function setFilter(key){
    activeFilter = activeFilter === key ? null : key;
    renderClassification();
    renderData();
}

function filterRows(){
    if(activeFilter === null)
        return allRows;
    return allRows.filter(row => splitClassification(row.action_classification).includes(activeFilter));
}

function renderData(){
    currentRows = filterRows();
    currentIndex = 0;
    dataListEl.innerHTML = '';

    if(!allRows.length){
        dataStatusEl.textContent = 'This session has no rows.';
        return;
    }

    if(!currentRows.length){
        dataStatusEl.textContent = 'No moves match this classification.';
        return;
    }

    dataStatusEl.textContent = currentRows.length + ' of ' + allRows.length + ' move'
        + (allRows.length === 1 ? '' : 's')
        + (activeFilter === null ? '' : ' · filtered by ' + classMeta(activeFilter).short)
        + ' in ' + selectedSession + ' — click a step to view it';

    currentRows.forEach((row, index) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'list-item data-row';

        const label = document.createElement('span');
        label.className = 'list-item-label data-label';

        const step = document.createElement('span');
        step.className = 'step-label';
        step.textContent = 'Step ' + row.step;
        label.appendChild(step);

        const badges = renderBadges(row.action_classification);
        if(badges)
            label.appendChild(badges);

        const info = document.createElement('span');
        info.className = 'list-item-meta';
        const rewardNum = Number(row.reward);
        const cumNum = Number(row.cumulative_reward);
        const rewardText = Number.isFinite(rewardNum) ? ' · reward ' + rewardNum : '';
        const cumText = Number.isFinite(cumNum) ? ' · cum ' + cumNum : '';
        info.textContent = 'move ' + row.action + ' · '
            + row.moves_left + ' → ' + row.next_moves_left + ' moves'
            + ' · t=' + formatTime(row.time)
            + ' · no-ops ' + (row.noops_before || 0)
            + rewardText
            + cumText;

        btn.append(label, info);
        btn.addEventListener('click', () => {
            lastTrigger = btn;
            showStep(index);
        });
        dataListEl.appendChild(btn);
    });
}

function renderBoard(el, code){
    el.innerHTML = '';
    if(!code)
        return;

    const size = Math.round(Math.sqrt(code.length));
    el.style.setProperty('--mini-size', size);

    for(const ch of code){
        const cell = document.createElement('div');
        cell.className = 'mini-cell';
        const color = COLORS[Number(ch)];
        if(color)
            cell.style.background = color;
        el.appendChild(cell);
    }
}

function addMeta(term, value){
    const wrap = document.createElement('div');
    const dt = document.createElement('dt');
    dt.textContent = term;
    const dd = document.createElement('dd');
    dd.textContent = value;
    wrap.append(dt, dd);
    return wrap;
}

function showStep(index){
    if(index < 0 || index >= currentRows.length)
        return;

    currentIndex = index;
    const row = currentRows[index];

    modalTitleEl.textContent = 'Step ' + row.step + ' · t=' + formatTime(row.time);
    renderBoard(modalBoardEl, row.board);
    renderBoard(modalNextBoardEl, row.next_board);

    modalActionEl.innerHTML = '';
    const swatch = document.createElement('span');
    swatch.className = 'action-swatch';
    const actionColor = COLORS[row.action];
    if(actionColor)
        swatch.style.background = actionColor;
    const actionText = document.createElement('span');
    actionText.textContent = 'Action ' + row.action;
    modalActionEl.append(swatch, actionText);

    modalClassificationEl.innerHTML = '';
    splitClassification(row.action_classification).forEach(label => {
        modalClassificationEl.appendChild(createBadge(label));
    });

    modalMetaEl.innerHTML = '';
    modalMetaEl.appendChild(addMeta(
        'Move',
        row.action + ' · ' + row.moves_left + ' → ' + row.next_moves_left + ' moves'
    ));
    modalMetaEl.appendChild(addMeta(
        'Flooded cells',
        row.flooded_before + ' → ' + row.flooded_after + ' (+' + row.new_cells + ')'
    ));
    modalMetaEl.appendChild(addMeta('Boundary after', String(row.boundary_cells)));
    modalMetaEl.appendChild(addMeta('No-ops before', String(row.noops_before || 0)));
    modalMetaEl.appendChild(addMeta('Client cells flooded', String(row.cells_flooded || 0)));
    modalMetaEl.appendChild(addMeta('Reward', Number.isFinite(Number(row.reward)) ? String(row.reward) : '—'));
    modalMetaEl.appendChild(addMeta('Cumulative reward', Number.isFinite(Number(row.cumulative_reward)) ? String(row.cumulative_reward) : '—'));
    modalMetaEl.appendChild(addMeta('Move time', formatTime(row.move_time)));
    modalMetaEl.appendChild(addMeta('Logged dt', formatTime(row.dt_ms)));
    modalMetaEl.appendChild(addMeta('Elapsed', formatTime(row.time)));
    modalMetaEl.appendChild(addMeta('Timestamp', row.timestamp || '—'));

    modalPrevBtn.disabled = index === 0;
    modalNextBtn.disabled = index === currentRows.length - 1;
    modalEl.hidden = false;
    modalNextBtn.focus();
}

function closeModal(){
    modalEl.hidden = true;
    if(lastTrigger)
        lastTrigger.focus();
}

modalCloseBtn.addEventListener('click', closeModal);
modalPrevBtn.addEventListener('click', () => showStep(currentIndex - 1));
modalNextBtn.addEventListener('click', () => showStep(currentIndex + 1));
modalEl.addEventListener('click', event => {
    if(event.target === modalEl)
        closeModal();
});
document.addEventListener('keydown', event => {
    if(modalEl.hidden)
        return;
    if(event.key === 'Escape')
        closeModal();
    else if(event.key === 'ArrowRight' && !modalNextBtn.disabled)
        showStep(currentIndex + 1);
    else if(event.key === 'ArrowLeft' && !modalPrevBtn.disabled)
        showStep(currentIndex - 1);
});

document.addEventListener('DOMContentLoaded', loadSessions);
