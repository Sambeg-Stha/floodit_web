'use strict';

const CONFIG = {
    size : 6,
    color : ['#ff2d2d', '#ffcc00', '#00e676', '#2d7dff', '#b14dff', '#00d5ff'],
    maxMove : 25,
}

const SIZE = CONFIG.size;
const NUM_COLORS = CONFIG.color.length;
const MAX_MOVE = CONFIG.maxMove;
const COLOR = CONFIG.color;

const DIRS = [[1,0], [-1,0], [0,1], [0,-1]];

// Boards are generated from a seed so any logged game can be replayed byte for
// byte. ?seed=N pins the first board of the visit; later NEW GAME presses keep
// counting up (N, N+1, ...) instead of drawing a fresh random seed.
const SEED_PARAM = new URLSearchParams(location.search).get('seed');

// Retry delays are bounded; after this many failures the move stays queued and
// the user sees the logging warning while a later retry is scheduled.
const START_RETRY_DELAYS = [300, 600, 1200, 2400, 4800];
const STEP_RETRY_DELAYS = [250, 500, 1000, 2000, 4000, 8000];
const PUMP_RETRY_DELAY = 5000;

let boardSeed = 0;
let seedCursor = parseSeed(SEED_PARAM);

let board;
let flooded;
let moves;
let gameOver;
let cellEls = [];

let sessionID = null;
let sessionStart = 0;
let stepCount = 0;
let lastStepT = 0;
let noopCount = 0;

// Each session gets its own start promise so steps for an old session can
// still be flushed after a new game has started.
const sessionStates = new Map();
// Ordered outgoing steps: [{ sessionId, payload }].
const outbox = [];
let pumping = false;
let pumpTimer = null;
let permanentLoggingWarning = false;

const boardEl = document.getElementById('board');
const movesEl = document.getElementById('moves');
const newGameBtn = document.getElementById('new-game');
const overlayEl = document.getElementById('overlay');
const overlayMessageEl = document.getElementById('overlay-message');
const playAgainBtn = document.getElementById('play-again');
const mainEl = document.querySelector('main');
const consentEl = document.getElementById('consent');
const consentAcceptBtn = document.getElementById('consent-accept');
const loggingWarningEl = document.getElementById('logging-warning');

let consentGiven = false;


function encodeBoard(b){
    return b.map(row => row.join('')).join('');
}

function parseSeed(value){
    if(value === null || value.trim() === '')
        return null;
    const n = Number(value);
    if(!Number.isInteger(n) || n < 0 || n > 0xFFFFFFFF)
        return null;
    return n >>> 0;
}

function nextSeed(){
    if(seedCursor !== null){
        const seed = seedCursor;
        seedCursor = (seedCursor + 1) >>> 0;
        return seed;
    }
    return Math.floor(Math.random() * 0x100000000) >>> 0;
}

function mulberry32(seed){
    let a = seed >>> 0;
    return function(){
        a = (a + 0x6D2B79F5) >>> 0;
        let t = a;
        t = Math.imul(t ^ (t >>> 15), t | 1);
        t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
        return ((t ^ (t >>> 14)) >>> 0) / 0x100000000;
    }
}

function encodeFlooded(mask){
    return mask.map(row => row.map(v => (v ? 1 : 0)).join('')).join('');
}

function countFlooded(mask){
    let total = 0;
    for(let r = 0; r < SIZE; r++){
        for(let c = 0; c < SIZE; c++){
            if(mask[r][c]) total += 1;
        }
    }
    return total;
}

function tMs(){
    return Math.round(performance.now() - sessionStart);
}

function sleep(ms){
    return new Promise(resolve => setTimeout(resolve, ms));
}

function setLoggingWarning(message){
    if(!loggingWarningEl)
        return;
    if(message){
        loggingWarningEl.textContent = message;
        loggingWarningEl.hidden = false;
    }else{
        loggingWarningEl.textContent = '';
        loggingWarningEl.hidden = true;
    }
}

function newSessionId(){
    return crypto.randomUUID
        ? crypto.randomUUID()
        : String(Date.now()) + Math.random().toString(16).slice(2);
}

async function postJSON(url, payload){
    const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });

    let data = null;
    try{
        data = await response.json();
    }catch(_){
        data = null;
    }

    if(!response.ok){
        const error = new Error((data && data.detail) || ('HTTP ' + response.status));
        error.status = response.status;
        error.data = data;
        throw error;
    }
    return data;
}

// Retry only transient failures. 4xx responses (except timeout/rate limit) are
// permanent and must not be retried.
async function retryPost(url, payload, delays){
    let lastError = null;
    for(let attempt = 0; attempt <= delays.length; attempt++){
        try{
            return await postJSON(url, payload);
        }catch(error){
            lastError = error;
            const status = error.status || 0;
            const transient = !status || status === 408 || status === 429 || status >= 500;
            if(!transient || attempt === delays.length)
                break;
            await sleep(delays[attempt]);
        }
    }
    throw lastError;
}

function ensureSessionReady(sessionId, startPayload){
    let state = sessionStates.get(sessionId);
    if(state && state.ready)
        return state.ready;

    if(!state){
        state = { id: sessionId, startPayload, ready: null };
        sessionStates.set(sessionId, state);
    }

    state.ready = (async () => {
        try{
            await retryPost('/api/session/start', startPayload, START_RETRY_DELAYS);
        }catch(error){
            // Allow a later pump/step to try starting this session again.
            state.ready = null;
            throw error;
        }
    })();

    return state.ready;
}

function startSession(){
    const id = newSessionId();
    sessionID = id;
    sessionStart = performance.now();
    stepCount = 0;
    lastStepT = 0;
    noopCount = 0;

    const startPayload = {
        session_id: id,
        size: SIZE,
        num_colors: NUM_COLORS,
        max_moves: MAX_MOVE,
        board: encodeBoard(board),
        seed: boardSeed,
    };
    const ready = ensureSessionReady(id, startPayload);
    ready.catch(() => {
        setLoggingWarning('Logging warning: could not start the session. Moves are queued and will retry.');
    });
    return ready;
}

function schedulePump(delay = 0){
    if(pumpTimer !== null)
        return;
    pumpTimer = setTimeout(() => {
        pumpTimer = null;
        pump();
    }, delay);
}

async function sendStep(item){
    const state = sessionStates.get(item.sessionId);
    try{
        return await retryPost('/api/session/step', item.payload, STEP_RETRY_DELAYS);
    }catch(error){
        if(error.status !== 404 || !state)
            throw error;

        // The server may have restarted and forgotten in-memory state. Start is
        // idempotent, so re-send it and then retry the same step.
        state.ready = null;
        await ensureSessionReady(item.sessionId, state.startPayload);
        return await retryPost('/api/session/step', item.payload, STEP_RETRY_DELAYS);
    }
}

async function pump(){
    if(pumping)
        return;
    pumping = true;

    try{
        while(outbox.length){
            const item = outbox[0];
            const state = sessionStates.get(item.sessionId);

            try{
                if(state)
                    await ensureSessionReady(item.sessionId, state.startPayload);

                await sendStep(item);
                outbox.shift();
                if(!permanentLoggingWarning)
                    setLoggingWarning('');
            }catch(error){
                if(error.status === 400 || error.status === 409){
                    // A rejected move cannot be repaired by retrying. Drop it,
                    // keep the warning visible, and continue with later moves.
                    console.error('step rejected by server', error, item.payload);
                    outbox.shift();
                    permanentLoggingWarning = true;
                    setLoggingWarning('Logging warning: a move was rejected by the server and was not saved.');
                    continue;
                }

                console.error('step send failed, will retry', error);
                setLoggingWarning('Logging warning: moves are queued and will retry automatically.');
                schedulePump(PUMP_RETRY_DELAY);
                break;
            }
        }
    }finally{
        pumping = false;
    }
}

function flushWithBeacon(){
    if(!navigator.sendBeacon)
        return false;
    while(outbox.length){
        const item = outbox[0];
        const blob = new Blob([JSON.stringify(item.payload)], { type: 'application/json' });
        const sent = navigator.sendBeacon('/api/session/step', blob);
        if(!sent)
            return false;
        outbox.shift();
    }
    return true;
}

function flushWithKeepalive(){
    while(outbox.length){
        const item = outbox[0];
        fetch('/api/session/step', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(item.payload),
            keepalive: true,
        }).catch(() => {});
        outbox.shift();
    }
}

function logStep(before, action, done, solved){
    const t = tMs();
    const payload = {
        session_id: sessionID,
        step: stepCount,
        t_ms: t,
        dt_ms: t - lastStepT,
        noops_before: noopCount,
        moves_left: before.moves,
        action: action,
        state: before.state,
        flooded: before.flooded,
        next_state: encodeBoard(board),
        next_flooded: encodeFlooded(flooded),
        cells_flooded: countFlooded(flooded) - before.floodedCount,
        next_moves_left: moves,
        done: done,
        solved: solved,
    };
    stepCount += 1;
    lastStepT = t;
    noopCount = 0;

    outbox.push({ sessionId: payload.session_id, payload });
    schedulePump();
}

function init(){
    boardSeed = nextSeed();
    const rand = mulberry32(boardSeed);

    board = Array.from({length : SIZE}, () =>
        Array.from({length : SIZE}, () =>
            Math.floor(rand() * NUM_COLORS)
        )
    );
    flooded = Array.from({length : SIZE}, () => Array(SIZE).fill(false));
    flooded[0][0] = true;
    expandFlood(board[0][0]);
    moves = MAX_MOVE;
    gameOver = false;
}

function buildCell(){
    boardEl.style.setProperty('--size', SIZE);
    boardEl.innerHTML = '';
    cellEls = [];
    for(let r = 0; r < SIZE; r++){
        const row = [];
        for(let c = 0; c < SIZE; c++){
            const el = document.createElement('button');
            el.type = 'button';
            el.className = 'cell';
            el.addEventListener('click', () => makeMove(board[r][c]));
            boardEl.appendChild(el);
            row.push(el);
        }
        cellEls.push(row);
    }
}

function paint(){
    const current = board[0][0];
    for(let r = 0; r < SIZE; r++){
        for(let c = 0; c < SIZE; c++){
            const colorIndex = board[r][c];
            const el = cellEls[r][c];
            el.style.background = COLOR[colorIndex];
            el.classList.toggle('current', colorIndex === current);
            el.setAttribute('aria-label', 'Row ' + (r + 1) + ' Column ' + (c + 1) + ', Color ' + (colorIndex + 1));
        }
    }
}

function expandFlood(color){
    const stack = [];
    for(let r = 0; r < SIZE; r++){
        for(let c = 0; c < SIZE; c++){
            if(flooded[r][c])
                stack.push([r,c]);
        }
    }

    while(stack.length > 0){
        const [r,c] = stack.pop();
        for(const [dr,dc] of DIRS){
            const nr = r + dr;
            const nc = c + dc;
            if(nr < 0 || nr >= SIZE || nc < 0 || nc >= SIZE)
                continue;
            if(flooded[nr][nc])
                continue;
            if(board[nr][nc] === color){
                flooded[nr][nc] = true;
                stack.push([nr,nc]);
            }
        }
    }
}

function flood(newcolor){
    const oldColor = board[0][0];
    if(newcolor == oldColor) return false;
    for(let r = 0; r < SIZE; r++){
        for(let c = 0; c< SIZE; c++){
            if(flooded[r][c])
                board[r][c] = newcolor;
        }
    }

    expandFlood(newcolor);
    return true;
}

function allFlooded(){
    for(let r = 0; r <SIZE; r++){
        for(let c = 0; c < SIZE; c++){
            if(!flooded[r][c])
                return false;
        }
    }

    return true;
}

function makeMove(colorIndex){
    if(!consentGiven || gameOver)
        return;

    if(colorIndex === board[0][0]){
        noopCount += 1;
        return;
    }

    const before = {
        state: encodeBoard(board),
        flooded: encodeFlooded(flooded),
        floodedCount: countFlooded(flooded),
        moves: moves,
    };

    if(!flood(colorIndex))
        return;

    moves -= 1;
    movesEl.textContent = moves;
    paint();

    const won = allFlooded();
    const done = won || moves === 0;
    logStep(before, colorIndex, done, won);

    if(won){
        endGame(true);
    }else if(moves === 0){
        endGame(false);
    }
}

function showConsent(){
    consentEl.hidden = false;
    if(mainEl)
        mainEl.inert = true;
    consentAcceptBtn.focus();
}

function acceptConsent(){
    consentGiven = true;
    consentEl.hidden = true;
    if(mainEl)
        mainEl.inert = false;
    startSession();
    newGameBtn.focus();
}

function newGame(){
    if(!consentGiven){
        showConsent();
        return;
    }

    overlayEl.hidden = true;
    init();
    paint();
    movesEl.textContent = moves;
    startSession();
    newGameBtn.focus();
}

function endGame(won){
    gameOver = true;
    overlayMessageEl.textContent = won
        ? 'You Flooded the Board in ' + (MAX_MOVE - moves) + ' moves!'
        : 'Out of Moves'
    overlayEl.hidden = false;
    playAgainBtn.focus();
}

playAgainBtn.addEventListener('click', newGame);
newGameBtn.addEventListener('click', newGame);
consentAcceptBtn.addEventListener('click', acceptConsent);

document.addEventListener('keydown', (event) =>{
    const n = Number(event.key);
    if(Number.isInteger(n) && n >= 1 && n <= NUM_COLORS){
        makeMove(n-1);
    }
});

// Only the final unload uses sendBeacon/keepalive; normal steps use fetch with
// bounded retries in the outbox above.
window.addEventListener('pagehide', () => {
    if(!flushWithBeacon())
        flushWithKeepalive();
});
window.addEventListener('beforeunload', () => {
    if(!flushWithBeacon())
        flushWithKeepalive();
});

document.addEventListener('DOMContentLoaded', () => {
    init();
    buildCell();
    paint();
    movesEl.textContent = moves;
    showConsent();
})
