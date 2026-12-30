/**
 * The two lanes of a conversation: what stays on this computer on the left, what the model gets on the right, and in
 * the middle, on the edge of the computer, an arrow for each crossing with what Ombria did to it. Steps are drawn in
 * the order they happened. The Detail tab of a chat draws them; the flow window draws a map instead (flowmap.js).
 *
 * The steps hold real values, so they are only ever shown on this computer. Text is inserted as text, never as HTML.
 */

// how much of a long text is shown before "Show all"
const SHORT_CHARS = 700;

// a placeholder of the masker, such as <PERSON_1>
const PLACEHOLDER = /<[A-Z][A-Z_]*_\d+>/g;

/**
 * Create an element with attributes and children. The flow window reads this file too, so it imports nothing.
 * @param {string} tag the tag name
 * @param {Object} attrs `class`, `text` and other attributes
 * @param {Array} children elements or strings; empty ones are skipped
 * @returns {HTMLElement} the element
 */
function h(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'text') node.textContent = value;
    else if (key === 'class') node.className = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

/**
 * Split a text into plain pieces and marked pieces: the placeholders on the model's side, the real values on this side.
 * @param {string} text the text
 * @param {Array<string>} values the real values to mark, or null to mark the placeholders
 * @returns {Array} strings and marks
 */
function marked(text, values) {
  // the longest value first, so a name inside a longer one is not marked alone
  const pattern = values
    ? (values.length ? new RegExp(values.slice().sort((a, b) => b.length - a.length).map((value) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'g') : null)
    : PLACEHOLDER;
  if (!pattern) return [text];
  const nodes = [];
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    // a secret is never put back, so its placeholder takes the color of the Hidden level
    const kind = values ? 'real' : match[0].startsWith('<SECRET_') ? 'ph secret' : 'ph';
    nodes.push(text.slice(last, match.index), h('mark', { class: kind, text: match[0] }));
    last = match.index + match[0].length;
  }
  nodes.push(text.slice(last));
  return nodes;
}

/**
 * Put a text in a block, marked, and cut when long until "Show all" is pressed.
 * @param {string} text the text
 * @param {Array<string>|null} values the real values to mark, or null to mark the placeholders
 * @returns {HTMLElement} the block
 */
function textBlock(text, values) {
  const block = h('div', { class: 'lane-text' });
  const fill = (full) => {
    const shown = full || text.length <= SHORT_CHARS ? text : `${text.slice(0, SHORT_CHARS)}…`;
    block.replaceChildren(...marked(shown, values));
    if (!full && text.length > SHORT_CHARS) {
      const more = h('button', { class: 'lane-more', type: 'button', text: `Show all (${text.length} characters)` });
      more.addEventListener('click', () => fill(true));
      block.append(more);
    }
  };
  fill(false);
  return block;
}

/**
 * Show the arguments of a tool call as readable lines.
 * @param {string} text the JSON arguments
 * @returns {string} one `name: value` line per argument
 */
function prettyArguments(text) {
  try {
    return Object.entries(JSON.parse(text)).map(([key, value]) => `${key}: ${typeof value === 'string' ? value : JSON.stringify(value)}`).join('\n');
  } catch {
    return text;
  }
}

/**
 * Build the card of one lane.
 * @param {string} side `here`, `model` or `none`
 * @param {string} who what the card is, in a few words
 * @param {Array<HTMLElement>} body its content
 * @returns {HTMLElement} the card
 */
function card(side, who, body) {
  return h('div', { class: `lane-card ${side}` }, [h('div', { class: 'lane-who', text: who }), ...body]);
}

/**
 * Build the middle of a row: the arrow across the edge of the computer, what Ombria did, and the values it swapped.
 * @param {string} direction `out` (to the model), `in` (from the model) or `stop` (never sent)
 * @param {string} label what Ombria did
 * @param {string} tone `masked`, `clear`, `structure` or `blocked`
 * @param {Array<Object>} swaps the placeholders with their values
 * @returns {HTMLElement} the middle
 */
function crossing(direction, label, tone, swaps = []) {
  // the values read in the direction of the arrow: the real one goes out as a placeholder and comes back as itself
  const list = swaps.map((swap) => {
    const real = h('span', { class: 'real', text: swap.value, title: swap.value });
    const placeholder = h('span', { class: swap.placeholder.startsWith('<SECRET_') ? 'ph secret' : 'ph', text: swap.placeholder });
    return h('div', { class: 'swap' }, direction === 'in' ? [placeholder, ' → ', real] : [real, ' → ', placeholder]);
  });
  return h('div', { class: `lane-mid ${direction} ${tone}` }, [
    h('div', { class: 'lane-arrow', 'aria-hidden': 'true' }),
    h('div', { class: 'lane-label', text: label }),
    list.length ? h('div', { class: 'lane-swaps' }, list) : null,
  ]);
}

/**
 * The verdict of a text that left while names could not be found.
 * @param {number} count how many values were masked anyway
 * @returns {{label: string, tone: string}} the words and their color
 */
function unchecked(count) {
  return { label: count ? `${count} masked, names not checked` : 'names not checked', tone: 'unchecked' };
}

/**
 * Say what Ombria did to a text on its way out.
 * @param {Object} step a `sent` step
 * @returns {{label: string, tone: string}} the words and their color
 */
export function outVerdict(step) {
  // a withheld output and a structure card say more than masking
  const sent = step.sent || '';
  if (sent.startsWith('result:') && sent.includes('output withheld')) return { label: 'only finished or failed leaves', tone: 'structure' };
  if (sent.startsWith('exit code:') && sent.includes('output withheld')) return { label: 'only the exit code leaves', tone: 'structure' };
  if (/^\[?(structure|table|fields)/i.test(sent) || sent.includes('fields (Table Schema)')) return { label: 'only the structure leaves', tone: 'structure' };
  const count = (step.swaps || []).length;
  // nothing can be masked in a picture, which matters more than what was masked in the text beside it
  if (step.picture) return { label: 'level 4: the whole pages or pictures leave', tone: 'clear' };
  // without a detector of names, a text with nothing masked is not a text with nothing private
  if (step.names_unchecked && !step.secrets_only) return unchecked(count);
  if (count) return { label: `Ombria masks ${count} ${count === 1 ? 'value' : 'values'}`, tone: 'masked' };
  if (step.secrets_only) return { label: 'level 4: leaves in clear', tone: 'clear' };
  return { label: step.clear === sent ? 'nothing to mask' : 'changed before leaving', tone: step.clear === sent ? 'clear' : 'masked' };
}

/**
 * Write the time of a step as hours and minutes.
 * @param {number} at seconds since 1970
 * @returns {string} for example 22:05
 */
function clock(at) {
  return at ? new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
}

/**
 * Build the rows of one step: a time line before each message of the user, then the step itself.
 * @param {Object} step a step of the API
 * @returns {Array<HTMLElement>} the rows
 */
function rows(step) {
  const values = (step.swaps || []).map((swap) => swap.value);

  // the progress of a turn is drawn by the flow window only: nothing crossed the edge of the computer
  if (['message', 'asked', 'running', 'ended'].includes(step.step)) return [];

  // the instructions of the project, which go with every message
  if (step.step === 'instructions') {
    const files = step.files || [];
    const count = (step.swaps || []).length;
    const verdict = step.names_unchecked && files.some((file) => file.level !== 4) ? unchecked(count) : count
      ? { label: `Ombria masks ${count} ${count === 1 ? 'value' : 'values'}`, tone: 'masked' }
      : files.length && files.every((file) => file.level === 4) ? { label: 'level 4: leaves in clear', tone: 'clear' }
        : { label: 'nothing to mask', tone: 'clear' };
    const list = files.length
      ? h('ul', { class: 'lane-files' }, files.map((file) => h('li', { class: `lv${file.level}` }, [
        h('b', { text: String(file.level) }), h('span', { text: file.path }),
        h('i', { text: file.level === 4 ? 'in clear, secrets masked' : 'masked' }),
      ])))
      : h('div', { class: 'lane-note', text: 'No instruction file in this project: only the rules of Ombria.' });
    return [h('div', { class: 'lane-row instructions' }, [
      card('here', 'Instructions, sent with every message', [list]),
      crossing('out', verdict.label, verdict.tone, step.swaps),
      card('model', 'The model reads them before each answer', step.sent ? [textBlock(step.sent, null)] : [h('div', { class: 'lane-note', text: 'The rules of Ombria and the files on the left.' })]),
    ])];
  }

  // a chat opened again: what was sent before is no longer known
  if (step.step === 'resumed') {
    return [h('div', { class: 'lane-break' }, [
      h('span', { text: `Chat reopened${step.at ? ` at ${clock(step.at)}` : ''}: the ${step.messages} earlier messages were sent in a previous session, and how they were masked is not kept.` }),
    ])];
  }

  // a message or a tool result going out
  if (step.step === 'sent') {
    const verdict = outVerdict(step);
    const user = step.role === 'user';
    const row = h('div', { class: `lane-row ${step.role}` }, [
      card('here', user ? 'You wrote' : `Result of ${step.tool || 'a tool'}, read here`, [textBlock(step.clear || '', values)]),
      crossing('out', verdict.label, verdict.tone, step.swaps),
      card('model', user ? 'The model reads' : 'The model gets the result', [textBlock(step.sent || '', null)]),
    ]);
    return user ? [h('div', { class: 'lane-time' }, [h('span', { text: clock(step.at) || 'Message' })]), row] : [row];
  }

  // the answer of the model coming back, with the tools it asks to run here
  if (step.step === 'received') {
    const calls = step.calls || [];
    const count = (step.swaps || []).length;
    const tools = calls.map((call) => call.tool).join(', ');
    const callBlocks = (side) => calls.map((call) => h('div', { class: 'lane-call' }, [
      h('span', { class: 'lane-call-name', text: call.tool }), textBlock(prettyArguments(call[side] || ''), side === 'received' ? null : values),
    ]));
    return [h('div', { class: 'lane-row received' }, [
      card('here', calls.length ? 'Runs here, with the real values' : 'You read', [
        step.clear && step.clear.trim() ? textBlock(step.clear, values) : null, ...callBlocks('clear'),
      ]),
      crossing('in', count ? `Ombria puts back ${count} ${count === 1 ? 'value' : 'values'}` : 'nothing to put back', count ? 'masked' : 'clear', step.swaps),
      card('model', calls.length ? `The model asks to run ${tools}` : 'The model answers', [
        step.received && step.received.trim() ? textBlock(step.received, null) : null, ...callBlocks('received'),
      ]),
    ])];
  }

  // what only the user sees: the output of a command, the changes to the data
  return [h('div', { class: 'lane-row local' }, [
    card('here', `Only for you: ${step.title || 'output'}`, [textBlock(step.clear || '', [])]),
    crossing('stop', 'stays here', 'blocked'),
    card('none', 'Not this copy', [h('div', { class: 'lane-note', text: 'The full copy stays on this computer. If the model gets a result, it is the next step.' })]),
  ])];
}

/**
 * Make the lanes in a box: a head with the three titles, then the steps. Call `update` with each answer of `flow`.
 * @param {HTMLElement} box where the lanes go
 * @param {Object} options `empty`, the text shown before the first step, and `scroller`, the element that scrolls
 * @returns {{update: Function, since: Function}} `update(result)` draws the new steps, `since()` gives what to ask next
 */
export function createLanes(box, options = {}) {
  const state = { since: 0, generation: -1 };
  const body = h('div', { class: 'lanes-body', role: 'log', 'aria-label': 'What left this computer, in order' });
  const empty = h('div', { class: 'lanes-empty', text: options.empty || 'Nothing has left this computer yet.' });
  box.replaceChildren(h('div', { class: 'lanes' }, [
    h('div', { class: 'lanes-head' }, [
      h('div', { class: 'lane-name here' }, [h('b', { text: 'On this computer' }), h('span', { text: 'only you see this' })]),
      h('div', { class: 'lane-name middle' }, [h('b', { text: 'Ombria' })]),
      h('div', { class: 'lane-name model' }, [h('b', { text: 'At the model' }), h('span', { text: 'leaves the computer' })]),
    ]),
    body,
  ]));
  body.append(empty);

  return {
    since: () => [state.since, state.generation],
    update(result) {
      // another chat starts the lanes again
      if (!result || result.error) return;
      if (result.generation !== state.generation) {
        body.replaceChildren(empty);
        state.generation = result.generation;
      }
      if (!result.steps.length) {
        state.since = result.next;
        return;
      }

      // follow the newest step unless the user scrolled up to read
      const scroller = options.scroller ? options.scroller() : null;
      const follow = !scroller || scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 40;
      empty.remove();
      for (const step of result.steps) body.append(...rows(step));
      state.since = result.next;
      if (scroller && follow) scroller.scrollTop = scroller.scrollHeight;
    },
  };
}
