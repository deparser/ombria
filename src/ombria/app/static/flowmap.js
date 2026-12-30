/**
 * The map of a conversation: where things are and what crosses the edge of the computer, as blocks and moving labels.
 *
 * The picture answers "what is protected, and by what", so its labels carry no text of the chat. Beside it the
 * conversation is listed move by move, with the first words of each, so the picture can be followed. The whole texts
 * are in the Detail tab of the chat (flowview.js).
 *
 * `createTeller` turns the steps of the API into the moves to play and touches no page, so it can be tested alone.
 */

import { outVerdict } from './flowview.js';

const SVG = 'http://www.w3.org/2000/svg';

// how long a label travels, and how long the picture rests after it, in milliseconds; the shorter times are used
// while newer moves wait, so the map stays with the chat
const TRAVEL = 600;
const REST = 500;
const HURRY_TRAVEL = 250;
const HURRY_REST = 100;

// the map is never left more than this many moves behind the chat
const MAX_BACKLOG = 6;

// the blocks: place, title, lines, and what a click says about them
const BLOCKS = {
  you: {
    box: [36, 205, 130, 84], title: 'You', lines: ['write and read', 'the real values'],
    about: 'You always see the real values. Ombria asks you before code runs or a file changes, unless you allowed it for the session, and before a tool of yours uses the internet, unless you always allowed that command.',
  },
  ombria: {
    box: [286, 190, 180, 114], title: 'Ombria', lines: ['masks what goes out', 'restores what comes back', 'decides every call'],
    about: 'The model never touches the computer: it can only ask. Ombria checks each request, does it or refuses it, and masks the result before it leaves. What it cannot recognize as private is not masked: check a file with "As the model sees it".',
  },
  files: {
    box: [286, 58, 180, 74], title: 'Your files', lines: ['each file has a level'],
    about: 'Level 1: the model does not even see it. Level 2: only the structure leaves. Level 3: names and other private values are masked. Level 4: leaves in clear, only the secrets are masked, and pages and pictures leave whole.',
  },
  sandbox: {
    box: [206, 372, 180, 84], title: 'Sandbox', lines: ['runs the code of the model', 'no internet'],
    about: 'The code the model writes runs here, and so do your tools without internet, on this computer, closed in by macOS: no internet, no level 1 files, no writing outside the project. It can read the real values of level 2 files, but then its output goes to you and not to the model, unless you allow it.',
  },
  outside: {
    box: [506, 372, 200, 84], title: 'Your tools', lines: ['scripts you gave', 'the internet to'],
    about: 'The scripts you made tools with internet, and git. They run outside the sandbox with your rights and the real values, so a calendar can be updated. The model chooses the arguments but cannot change the scripts, and you see the exact command first. Ombria does not see what a script does on the internet.',
  },
  model: {
    box: [850, 197, 190, 100], title: 'The model', lines: ['sees placeholders', 'never opens a file'],
    about: 'The model runs at your provider. It gets the masked text and answers with the same placeholders. It has no access to your computer.',
  },
  services: {
    box: [850, 372, 190, 84], title: 'Internet services', lines: ['such as your calendar'],
    about: 'The services your tools talk to, with the real values: an event is written in your calendar with its real title. The model does not take part in this.',
  },
};

// the wires, each drawn from its first block to its second
const WIRES = {
  'you-ombria': 'M166 247 H286',
  'ombria-model': 'M466 247 H850',
  'ombria-files': 'M376 190 V132',
  'ombria-sandbox': 'M330 304 V372',
  'ombria-outside': 'M430 304 V338 H606 V372',
  'outside-services': 'M706 414 H850',
};

// the edge of the computer; when the model runs here too, the edge goes around it
const EDGE = 'M20 40 H732 Q740 40 740 48 V500 Q740 508 732 508 H20 Q12 508 12 500 V48 Q12 40 20 40 Z';
const EDGE_LOCAL = 'M20 40 H1044 Q1052 40 1052 48 V322 Q1052 330 1044 330 H748 Q740 330 740 338 V500 Q740 508 732 508 H20 Q12 508 12 500 V48 Q12 40 20 40 Z';

// the way out the sandbox does not have
const CLOSED_WAY = 'M296 456 V486 H740';

/**
 * Write a number with its noun.
 * @param {number} count the number
 * @param {string} noun the noun, regular
 * @returns {string} for example `2 values`
 */
function many(count, noun) {
  return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

/**
 * Say that private values were replaced.
 * @param {number} count how many, at least one
 * @returns {string} the start of a sentence
 */
function hiddenValues(count) {
  return count === 1 ? '1 private value became a placeholder' : `${count} private values became placeholders`;
}

/**
 * Make one move of the map.
 * @param {string} from the block it leaves
 * @param {string} to the block it reaches
 * @param {string} label the words that travel
 * @param {string} tone `real`, `masked`, `clear`, `structure`, `unchecked` or `stop`
 * @param {string} title what happens
 * @param {string} guard what protects you in this move
 * @param {string} text the words that move, for the list of the conversation
 * @returns {Object} the scene
 */
function move(from, to, label, tone, title, guard, text = '') {
  return { from, to, label, tone, title, guard, text: brief(text) };
}

/**
 * Keep the start of a text, on one line.
 * @param {string} text the text, or nothing
 * @returns {string} at most 160 characters
 */
function brief(text) {
  const line = String(text || '').replace(/\s+/g, ' ').trim();
  return line.length > 160 ? `${line.slice(0, 160)}…` : line;
}

/**
 * Say what a tool call asks for: its name and the values of its arguments.
 * @param {Object} call a call of a `received` step
 * @param {string} side `clear` for the real values, `received` for what the model wrote
 * @returns {string} for example `read: notes/meeting.md`
 */
function asks(call, side) {
  let values = call[side] || '';
  try { values = Object.values(JSON.parse(values)).join(' · '); } catch { /* not complete JSON: shown as it is */ }
  return values ? `${call.tool}: ${values}` : call.tool;
}

/**
 * The moves of a tool call, from Ombria to the place where it runs.
 * @param {Object} call a call of a `received` step
 * @returns {Array<Object>} the scenes
 */
function callScenes(call) {
  const name = call.tool;
  if (call.place === 'sandbox') {
    return [move('ombria', 'sandbox', 'code', 'real', `The code goes to the sandbox (${name})`,
      'It runs on this computer with the internet closed, so it cannot send anything out.', asks(call, 'clear'))];
  }
  if (call.place === 'outside') {
    // whether a program used the internet is not known, only that it could
    return [move('ombria', 'outside', 'real values', 'real', `Ombria runs your tool (${name})`,
      'The real values are put back here, on this computer. The model does not see them.', asks(call, 'clear')),
    move('outside', 'services', 'may connect', 'real', 'Your tool can use the internet',
      'It runs outside the sandbox because you allowed it. This traffic does not go through the model, and Ombria does not see it.')];
  }
  return [move('ombria', 'files', name, 'real', `Ombria works on your files itself (${name})`,
    'The level of each file decides what can leave.', asks(call, 'clear'))];
}

/**
 * Follow a conversation and tell it as moves. A call is drawn in its place only once it is known to run there: after
 * your yes, or when its result is back, so a refused call never seems to have run.
 * @returns {function(Object): Array<Object>} gives the scenes of the next step, in order
 */
export function createTeller() {
  // the calls whose result has not gone to the model yet, in order
  let calls = [];
  const places = { code: 'sandbox', 'file changes': 'files', deletions: 'files', 'your tools': 'outside', 'git actions': 'outside' };

  return (step) => {
    // the calls that were left open when a turn was stopped are not part of the next one
    if (step.step === 'received') calls = (step.calls || []).map((call) => ({ ...call, state: 'asked' }));

    // the tools run one after the other. Ombria's own work on the files is drawn at once; code and programs wait for
    // your yes, or for their result
    if (step.step === 'running') {
      const call = calls.find((item) => !item.ran);
      if (!call) return [];
      call.ran = true;
      if (call.place !== 'files') return [];
      call.shown = true;
      return callScenes(call);
    }

    // an answer of the user is about the call that is running
    if (step.step === 'asked') {
      const running = calls.filter((item) => item.ran).at(-1);
      const call = running && running.place === places[step.group] ? running
        : calls.find((item) => item.state === 'asked' && item.place === places[step.group]);
      const found = scenes(step);
      if (!call || step.outcome === 'waiting') return found;
      call.state = step.outcome === 'denied' || step.outcome === 'read-only' ? 'refused' : 'started';
      return call.state === 'started' ? [...found, ...callScenes(call)] : found;
    }

    // the results go to the model in the order of the calls
    if (step.step === 'sent' && step.role === 'tool') {
      const call = calls.shift();
      const [back, out] = scenes(step);
      if (call && call.state === 'refused') return [{ ...out, title: 'The model is told that it was refused' }];
      return call && call.state === 'asked' && !call.shown ? [...callScenes(call), back, out] : [back, out];
    }
    return scenes(step);
  };
}

/**
 * The moves of one step alone.
 * @param {Object} step a step of the API
 * @returns {Array<Object>} the scenes, in order
 */
function scenes(step) {
  if (step.step === 'instructions') {
    const files = (step.files || []).length;
    const count = (step.swaps || []).length;
    return [move('ombria', 'model', count ? `${count} masked` : 'instructions', count ? 'masked' : 'clear',
      files ? `The rules of Ombria and ${many(files, 'instruction file')} go with every message` : 'The rules of Ombria go with every message',
      count ? `${hiddenValues(count)}.` : 'Nothing private was found in them.')];
  }

  // the message is drawn as soon as it is written, before it is masked
  if (step.step === 'message') {
    return [{ ...move('you', 'ombria', 'your message', 'real', 'You write a message', 'It is still on this computer.', step.text), head: true }];
  }

  if (step.step === 'ended') {
    return [move('ombria', 'you', step.outcome, 'stop', step.outcome === 'stopped' ? 'You stopped the turn' : 'The turn failed',
      'The chat says what happened.')];
  }

  // a question to the user: nothing moves until the answer
  if (step.step === 'asked') {
    const what = { code: 'run code', 'file changes': 'change a file', deletions: 'move files to the Trash', 'your tools': 'run your tool, with internet', 'git actions': 'use git',
      output: 'send the output of the code', unmasked: 'send text while names cannot be checked', continue: 'go on with more tools' }[step.group] || step.group;
    return [{
      waiting: move('ombria', 'you', '?', 'real', `Ombria asks you: may the model ${what}?`, 'Nothing happens until you answer.'),
      allowed: move('you', 'ombria', 'yes', 'clear', 'You allowed it', 'Only this request goes on, unless you chose to allow them all.'),
      denied: move('you', 'ombria', 'no', 'stop', 'Not allowed', 'Nothing was done. The model is only told that it was refused.'),
      automatic: move('ombria', 'ombria', 'allowed', 'clear', `Allowed without asking: ${what}`, 'You chose this for the session. The limits of the sandbox stay.'),
      'read-only': move('ombria', 'ombria', 'refused', 'stop', `Refused: ${what}`, 'The chat is in read-only mode.'),
    }[step.outcome]].filter(Boolean);
  }

  // a message or a result on its way out: it reaches Ombria with the real values, and leaves as the verdict says
  if (step.step === 'sent') {
    const verdict = outVerdict(step);
    const count = (step.swaps || []).length;
    const label = { masked: count ? `${count} masked` : 'changed', structure: 'structure only', clear: step.picture ? 'whole pages' : step.secrets_only ? 'in clear' : 'nothing private found',
      unchecked: 'names not checked' }[verdict.tone];
    const guard = {
      masked: count ? `${hiddenValues(count)} before leaving Ombria.` : 'Ombria changed the text before it left.',
      structure: 'The values stay on this computer. The model only learns the shape or the outcome.',
      clear: step.picture ? 'You chose level 4 for this file: its pages or pictures leave whole, and nothing can be masked in them.' : step.secrets_only ? 'You chose level 4 for this: only the secrets are masked.' : 'Ombria checked the text and found nothing to mask.',
      unchecked: 'The detector of names was not available: names may have left in clear.',
    }[verdict.tone];
    const out = (title) => move('ombria', 'model', label, verdict.tone, title, guard, step.sent);
    if (step.role === 'user') return [out('The message goes to the model')];
    const place = step.place || 'files';
    const back = move(place, 'ombria', 'result', 'real', { sandbox: 'The code is done', outside: 'Your tool is done', files: 'The work on the files is done' }[place],
      'The result is still on this computer.', step.clear);
    return [back, out('The result goes to the model')];
  }

  // the model answers, or asks for something to be done here
  if (step.step === 'received') {
    const calls = step.calls || [];
    if (calls.length) {
      return [move('model', 'ombria', 'request', 'masked', `The model asks for ${calls.map((call) => call.tool).join(', ')}`,
        'It can only ask. Ombria decides.', calls.map((call) => asks(call, 'received')).join(' | '))];
    }
    const count = (step.swaps || []).length;
    return [move('model', 'ombria', count ? 'placeholders' : 'answer', 'masked', 'The model answers', 'It wrote the answer without knowing the hidden values.', step.received),
      move('ombria', 'you', count ? `${count} restored` : 'answer', 'real', 'You read the answer',
        count ? `Ombria put ${many(count, 'real value')} back, on this computer.` : 'There was nothing to put back.', step.clear)];
  }

  if (step.step === 'local') {
    return [move('ombria', 'you', 'full output', 'real', 'You see the full output', 'This copy stays on this computer. What goes to the model is decided next.', step.clear)];
  }
  return [];
}

// an invented conversation that passes through every block, for who has not sent a message yet
const EXAMPLE = [
  { step: 'message', text: 'When do I see Anna Verdi? Add it to my calendar.' },
  { step: 'sent', role: 'user', clear: 'a', sent: 'When do I see <PERSON_1>? Add it to my calendar.', swaps: [{}] },
  { step: 'received', calls: [{ tool: 'python', place: 'sandbox', clear: 'read notes/agenda.md', received: 'read notes/agenda.md' }] },
  { step: 'asked', group: 'code', outcome: 'waiting' },
  { step: 'asked', group: 'code', outcome: 'allowed' },
  { step: 'local', clear: 'Friday 10:00, Anna Verdi' },
  { step: 'sent', role: 'tool', place: 'sandbox', clear: 'exit code: 0', sent: 'exit code: 0 [output withheld]', swaps: [] },
  { step: 'received', calls: [{ tool: 'calendar', place: 'outside', clear: 'add "Anna Verdi" Friday 10:00', received: 'add "<PERSON_1>" Friday 10:00' }] },
  { step: 'asked', group: 'your tools', outcome: 'waiting' },
  { step: 'asked', group: 'your tools', outcome: 'allowed' },
  { step: 'sent', role: 'tool', place: 'outside', clear: 'added: Anna Verdi', sent: 'added: <PERSON_1>', swaps: [{}] },
  { step: 'received', received: 'Done: <PERSON_1> is in your calendar on Friday at 10:00.', clear: 'Done: Anna Verdi is in your calendar on Friday at 10:00.', swaps: [{}] },
];

/**
 * Create an SVG element.
 * @param {string} tag the tag name
 * @param {Object} attrs its attributes, and `text`
 * @param {Array<Element>} children its children
 * @returns {SVGElement} the element
 */
function s(tag, attrs = {}, children = []) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'text') node.textContent = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

/**
 * Draw one block, which explains itself when pressed.
 * @param {string} id the block
 * @param {function(string): void} onPick called with the id
 * @returns {SVGElement} the block
 */
function drawBlock(id, onPick) {
  const { box: [x, y, width, height], title, lines } = BLOCKS[id];
  const middle = x + width / 2;
  const group = s('g', { class: `map-block ${id}`, 'data-id': id, tabindex: '0', role: 'button', 'aria-label': `${title}: ${lines.join(', ')}. Explain` }, [
    s('rect', { x, y, width, height, rx: 6 }),
    s('text', { class: 'map-title', x: middle, y: y + 24, text: title }),
    ...lines.map((line, index) => s('text', { class: 'map-line', x: middle, y: y + 43 + index * 16, text: line })),
  ]);
  // the four levels, in the colors they have everywhere
  if (id === 'files') {
    for (const level of [1, 2, 3, 4]) {
      const at = middle - 51 + (level - 1) * 34;
      group.append(s('circle', { class: `map-level lv${level}`, cx: at, cy: y + 59, r: 8 }), s('text', { class: 'map-level-number', x: at, y: y + 63, text: level }));
    }
  }
  group.addEventListener('click', () => onPick(id));
  group.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.stopPropagation(); onPick(id); }
  });
  return group;
}

/**
 * Make the map in a box. Call `update` with each answer of `flow`.
 * @param {HTMLElement} box where the map goes
 * @returns {{update: Function, since: Function}} `update(result)` queues the new moves, `since()` gives what to ask next
 */
export function createMap(box) {
  // everything played or to be played; `at` is the move on screen, `token` the animation running, 0 for none
  const state = { since: 0, generation: -1, list: [], at: -1, live: true, playing: true, example: false, busy: false, token: 0, ticket: 0 };
  const still = window.matchMedia('(prefers-reduced-motion: reduce)');

  // the picture: the edge of the computer first, then the wires, the blocks and the label that travels
  const wires = Object.fromEntries(Object.entries(WIRES).map(([id, d]) => [id, s('path', { class: 'map-wire', d })]));
  const parcelText = s('text', { class: 'map-parcel-text', y: 4 });
  const parcelBox = s('rect', { y: -12, height: 24, rx: 12 });
  const parcel = s('g', { class: 'map-parcel', visibility: 'hidden' }, [parcelBox, parcelText]);
  const cloud = s('text', { class: 'map-place', x: 945, y: 28, 'text-anchor': 'middle', text: 'Internet' });
  const blocks = Object.fromEntries(Object.keys(BLOCKS).map((id) => [id, drawBlock(id, explain)]));
  const edge = s('path', { class: 'map-computer', d: EDGE });
  const picture = s('svg', { class: 'map', viewBox: '0 0 1060 520', role: 'group', 'aria-label': 'Where your data goes' }, [
    edge,
    s('text', { class: 'map-place', x: 24, y: 28, text: 'This computer' }), cloud,
    ...Object.values(wires),
    s('path', { class: 'map-wire closed', d: CLOSED_WAY }),
    s('path', { class: 'map-cross', d: 'M733 479 l14 14 M747 479 l-14 14' }),
    s('text', { class: 'map-line closed', x: 560, y: 480, text: 'no way out' }),
    ...Object.values(blocks), parcel,
  ]);

  // the words under the picture, and the controls
  const make = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) key === 'text' ? node.textContent = value : node.setAttribute(key, value);
    node.append(...children);
    return node;
  };
  const title = make('div', { class: 'map-what' });
  const guard = make('div', { class: 'map-guard' });
  const count = make('span', { class: 'map-count' });
  const button = (text, run) => { const node = make('button', { type: 'button', class: 'map-btn', text }); node.addEventListener('click', run); return node; };
  const back = button('Back', () => goTo(state.at - 1));
  const next = button('Next', () => goTo(state.at + 1));
  const play = button('Pause', () => {
    state.playing = !state.playing;
    if (state.playing) run(); else { state.token = 0; draw(state.at, 1); }
    controls();
  });
  const example = button('Play an example', () => (state.example ? leaveExample() : startExample()));
  const about = make('div', { class: 'map-about', role: 'status' });
  const log = make('ol', { class: 'map-log' });
  box.replaceChildren(
    make('div', { class: 'map-main' },
      make('div', { class: 'map-scroll' }, picture),
      make('div', { class: 'map-panel' },
        make('div', { class: 'map-words', 'aria-live': 'polite' }, title, guard),
        make('div', { class: 'map-controls' }, back, play, next, count, example)),
      about),
    make('aside', { class: 'map-chat', 'aria-label': 'The conversation, move by move' }, make('h2', { text: 'Conversation' }), log),
  );

  // how much of which conversation is in the list
  let logged = { list: null, count: 0 };

  /** Write the moves played so far beside the picture, and mark the one on screen. */
  function drawLog() {
    if (logged.list !== state.list || logged.count > state.list.length) {
      log.replaceChildren();
      logged = { list: state.list, count: 0 };
    }
    const grown = logged.count <= state.at;
    for (; logged.count <= state.at; logged.count += 1) {
      const scene = state.list[logged.count];
      const index = logged.count;
      const entry = make('button', { type: 'button', class: `map-entry ${scene.tone}` },
        make('b', { text: scene.head ? 'You' : scene.title }), make('span', { text: scene.text }));
      entry.addEventListener('click', () => goTo(index));
      log.append(make('li', scene.head ? { class: 'head' } : {}, entry));
    }
    for (const [index, item] of [...log.children].entries()) item.classList.toggle('now', index === state.at);

    // new moves are followed to the end; a move gone back to is brought into view
    const current = log.children[state.at];
    if (grown) log.scrollTop = log.scrollHeight;
    else if (current) log.scrollTop = current.offsetTop - log.clientHeight / 2;
  }

  // turns the steps of the conversation into moves; a new one starts with each chat
  let tell = createTeller();

  // the conversation waits here while the example plays
  let kept = null;

  /** Show what a block is, and what it can and cannot do. */
  function explain(id) {
    for (const [key, node] of Object.entries(blocks)) node.classList.toggle('picked', key === id);
    about.replaceChildren(make('b', { text: BLOCKS[id].title }), make('span', { text: BLOCKS[id].about }));
  }

  /** Bring the buttons in line with where the map is. */
  function controls() {
    drawLog();
    back.disabled = state.at <= 0;
    next.disabled = state.at >= state.list.length - 1;
    play.disabled = !state.list.length;
    play.textContent = state.playing ? 'Pause' : 'Play';
    count.textContent = state.list.length ? `${state.at + 1} of ${state.list.length}` : '';
    example.textContent = state.example ? 'Back to the conversation' : 'Play an example';
  }

  /**
   * Draw a move at a point of its way.
   * @param {number} index the move
   * @param {number} share how much of the way is done, from 0 to 1
   */
  function draw(index, share) {
    const scene = state.list[index];
    for (const wire of Object.values(wires)) wire.classList.remove('on');
    for (const node of Object.values(blocks)) node.classList.remove('on', 'busy');
    if (!scene) { parcel.setAttribute('visibility', 'hidden'); return; }
    blocks[scene.from].classList.add('on');
    if (share >= 1) blocks[scene.to].classList.add('on');

    // the wire may be drawn the other way round; a move that stays in a block has none
    const forward = wires[`${scene.from}-${scene.to}`];
    const wire = forward || wires[`${scene.to}-${scene.from}`];
    let point = { x: BLOCKS[scene.from].box[0] + BLOCKS[scene.from].box[2] / 2, y: BLOCKS[scene.from].box[1] - 4 };
    if (wire) {
      wire.classList.add('on');
      // the label stops before the block, so it never covers its words
      const length = wire.getTotalLength();
      const way = 0.12 + 0.46 * share;
      point = wire.getPointAtLength(length * (forward ? way : 1 - way));
    }
    parcel.setAttribute('class', `map-parcel ${scene.tone}`);
    parcelText.textContent = scene.label;
    const width = parcelText.getComputedTextLength() + 20;
    parcelBox.setAttribute('x', -width / 2);
    parcelBox.setAttribute('width', width);
    parcel.setAttribute('transform', `translate(${point.x} ${point.y})`);
    parcel.setAttribute('visibility', 'visible');
    title.textContent = `${state.example ? 'Example · ' : ''}${scene.title}`;
    guard.textContent = scene.guard;
    guard.className = `map-guard ${scene.tone}`;

    // the turn is still open and nothing newer is known: the block that has the work shows it
    if (share >= 1 && state.busy && !state.example && index === state.list.length - 1) blocks[scene.to].classList.add('busy');
  }

  /** Tell whether newer moves wait for the one on screen. */
  const behind = () => !state.example && state.at < state.list.length - 1;

  /**
   * Animate one move.
   * @param {number} index the move
   * @param {number} token stops the animation when another one starts
   * @returns {Promise<void>} done at the end of the way
   */
  function travel(index, token) {
    return new Promise((resolve) => {
      if (still.matches) { draw(index, 1); resolve(); return; }
      const start = performance.now();
      const frame = (now) => {
        if (token !== state.token) { resolve(); return; }
        const share = Math.min(1, Math.max(0, (now - start) / (behind() ? HURRY_TRAVEL : TRAVEL)));
        // slow at both ends
        draw(index, share < 0.5 ? 2 * share * share : 1 - ((2 - 2 * share) ** 2) / 2);
        if (share < 1) requestAnimationFrame(frame); else resolve();
      };
      requestAnimationFrame(frame);
    });
  }

  /** Play the moves that were not shown yet, one after the other. */
  async function run() {
    const token = state.token = ++state.ticket;
    while (token === state.token && state.playing && state.at < state.list.length - 1) {
      state.at += 1;
      controls();
      await travel(state.at, token);
      if (token !== state.token) return;
      await new Promise((resolve) => { setTimeout(resolve, behind() ? HURRY_REST : REST); });
    }
    if (token !== state.token) return;
    // the turn may have ended while the last label was moving
    state.token = 0;
    if (state.at >= 0) draw(state.at, 1);
  }

  /** Show one move and stay there. */
  function goTo(index) {
    if (index < 0 || index >= state.list.length) return;
    state.playing = false;
    state.at = index;
    controls();
    const token = state.token = ++state.ticket;
    travel(index, token).then(() => { if (token === state.token) state.token = 0; });
  }

  /** Put the picture back to its start, with the words of an empty conversation. */
  function rest() {
    state.token = 0;
    state.at = -1;
    draw(-1, 0);
    title.textContent = 'Send a message in the main window, or play an example';
    guard.textContent = 'Each move is drawn here as it happens. Click a block to know what it can and cannot do.';
    guard.className = 'map-guard';
    controls();
  }

  /** Play the invented conversation; the real one goes on being collected. */
  function startExample() {
    kept = state.list;
    Object.assign(state, { example: true, list: EXAMPLE.flatMap(createTeller()), playing: true });
    rest();
    run();
  }

  /** Go back to the real conversation, at its last move. */
  function leaveExample() {
    Object.assign(state, { example: false, list: kept, playing: true });
    kept = null;
    rest();
    if (state.list.length) { state.at = state.list.length - 1; controls(); draw(state.at, 1); }
  }

  rest();
  return {
    since: () => [state.since, state.generation],
    update(result) {
      if (!result || result.error) return;

      // the model may be on this computer, and then the picture must not say it is on the internet
      edge.setAttribute('d', result.local_model ? EDGE_LOCAL : EDGE);
      cloud.setAttribute('y', result.local_model ? 356 : 28);
      BLOCKS.model.about = result.local_model
        ? 'The model runs on this computer, so nothing goes to a provider. It still gets the masked text, and still has no access to your files.'
        : 'The model runs at your provider. It gets the masked text and answers with the same placeholders. It has no access to your computer.';
      const list = state.example ? kept : state.list;
      const settled = state.busy !== Boolean(result.busy);
      state.busy = Boolean(result.busy);

      // another chat starts from nothing; a window just opened shows where the chat is now, without replaying it
      const opened = state.generation === -1;
      if (result.generation !== state.generation) {
        state.generation = result.generation;
        list.length = 0;
        tell = createTeller();
        if (!state.example) rest();
      }
      state.since = result.next;
      list.push(...result.steps.flatMap(tell));
      if (state.example) return;
      if (opened) state.at = Math.max(-1, list.length - 2);

      // a new message brings the map back to the chat, even after Pause or Back
      else if (result.steps.some((step) => step.step === 'message')) state.playing = true;

      // a map left behind skips to the latest moves
      if (state.playing && list.length - 1 - state.at > MAX_BACKLOG) state.at = list.length - 1 - MAX_BACKLOG;
      controls();
      if (state.playing && state.token === 0 && state.at < list.length - 1) run();
      else if (settled && state.at >= 0 && state.token === 0) draw(state.at, 1);
      else if (state.playing && state.at === -1 && list.length) run();
    },
  };
}
