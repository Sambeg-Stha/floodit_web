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

const boardEl = document.getElementById('board');
const movesEl = document.getElementById('moves');
const newGameBtn = document.getElementById('new-game');
const overlayEl = document.getElementById('overlay');
const overlayMessageEl = document.getElementById('overlay-message');
const playAgainBtn = document.getElementById('play-again');
const mainEl = document.querySelector('main');
const consentEl = document.getElementById('consent');
const consentAcceptBtn = document.getElementById('consent-accept');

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

function startSession(){
    sessionID = crypto.randomUUID
        ? crypto.randomUUID()
        : String(Date.now()) + Math.random().toString(16).slice(2);
    sessionStart = performance.now();
    stepCount = 0;
    lastStepT = 0;
    noopCount = 0;

    fetch('/api/session/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            session_id: sessionID,
            size: SIZE,
            num_colors: NUM_COLORS,
            max_moves: MAX_MOVE,
            board: encodeBoard(board),
            seed: boardSeed,
        }),
    }).catch(err => console.error('session start failed', err));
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

    fetch('/api/session/step', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        keepalive: true,
        body: JSON.stringify(payload),
    }).catch(err => console.error('log step failed', err));
}

function init(){
    boardSeed = nextSeed();
    const rand = mulberry32(boardSeed);

    board = Array.from({length : SIZE}, () =>
        Array.from({length: SIZE}, () =>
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

document.addEventListener('DOMContentLoaded', () => {
    init();
    buildCell();
    paint();
    movesEl.textContent = moves;
    showConsent();
})

