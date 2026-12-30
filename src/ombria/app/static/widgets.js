/**
 * Ombria desktop app: the widgets of the window.
 *
 * - the small primitives every view builds with: elements, icons, sheets, menus and the focus trap
 * - the code editor and the model's view: CodeMirror 6 (MIT)
 * - the terminal: xterm.js (MIT)
 *
 * The libraries are vendored ES modules (see scripts/vendor_web.py): no build step and no network. Text from files
 * is only ever given to the libraries as text, never as HTML.
 */
import { Compartment, EditorState, RangeSet, RangeSetBuilder, StateEffect, StateField } from '@codemirror/state';
import {
  Decoration, EditorView, GutterMarker, drawSelection, gutter, highlightActiveLine, highlightActiveLineGutter,
  highlightSpecialChars, keymap, lineNumbers,
} from '@codemirror/view';
import {
  defaultKeymap, history, historyKeymap, indentLess, indentMore, redo, selectAll, toggleComment, undo,
} from '@codemirror/commands';
import { HighlightStyle, bracketMatching, indentOnInput, syntaxHighlighting } from '@codemirror/language';
import { highlightSelectionMatches, openSearchPanel, search, searchKeymap } from '@codemirror/search';
import { python } from '@codemirror/lang-python';
import { json } from '@codemirror/lang-json';
import { markdown } from '@codemirror/lang-markdown';
import { javascript } from '@codemirror/lang-javascript';
import { tags } from '@lezer/highlight';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';

// ---------------------------------------------------------------- elements

/**
 * Build an element. Text is set with `textContent`, so it is never read as HTML.
 * @param {string} tag the tag name
 * @param {Object} attrs `class`, `text`, `on` (event handlers) and any other attribute
 * @param {Array<Node|string>} children the child nodes, strings become text nodes
 * @returns {HTMLElement} the new element
 */
export function h(tag, attrs, children) {
  // create the element and apply the attributes
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') element.className = value;
    else if (key === 'text') element.textContent = value;
    else if (key === 'on') for (const [name, handler] of Object.entries(value)) element.addEventListener(name, handler);
    else element.setAttribute(key, value);
  }

  // add the children
  for (const child of children || []) element.append(child);
  return element;
}

/**
 * Remove every child of an element.
 * @param {HTMLElement} element the element
 */
export function clear(element) {
  element.replaceChildren();
}

/**
 * Let the keyboard press an element that is not a button, such as a row of a list: it joins the Tab order, and
 * Enter or Space on it act as a click. Buttons inside it keep their own keys.
 * @param {HTMLElement} element the element, which already handles `click`
 * @returns {HTMLElement} the same element
 */
export function pressable(element) {
  element.tabIndex = 0;
  element.addEventListener('keydown', (event) => {
    if (event.target !== element || (event.key !== 'Enter' && event.key !== ' ')) return;
    event.preventDefault();
    element.click();
  });
  return element;
}

// ---------------------------------------------------------------- icons

// one set of stroke drawings on a 16 by 16 grid; file types keep a muted hue of their own, which carries no meaning
const SVG_NS = 'http://www.w3.org/2000/svg';
const PAGE = 'M4 1.5h5.5L13 5v9.5H4z M9.5 1.5V5H13';
export const ICONS = {
  chevron: { d: 'M6 4l4 4-4 4' },
  branch: { d: 'M4.500 2.500v8 M11.500 5.500c0 3-7 2.500-7 5.500 M4.500 2.500a1 1 0 100 .01 M11.500 4.500a1 1 0 100 .01 M4.500 12a1 1 0 100 .01' },
  close: { d: 'M4 4l8 8 M12 4l-8 8' },
  plus: { d: 'M8 3v10 M3 8h10' },
  minus: { d: 'M3 8h10' },
  more: { d: 'M3.500 8a.8.8 0 100 .01 M8 8a.8.8 0 100 .01 M12.500 8a.8.8 0 100 .01' },
  undo: { d: 'M5.500 3.500L3 6l2.500 2.500 M3 6h6.500a3 3 0 010 6H6' },
  redo: { d: 'M10.500 3.500L13 6l-2.500 2.500 M13 6H6.500a3 3 0 000 6H10' },
  open: { d: 'M6 3h7v7 M13 3L6 10' },
  dot: { d: 'M8 5.500a2.500 2.500 0 100 5 2.500 2.500 0 100-5', fill: true },
  split: { d: 'M2 3h12v10H2z M8 3v10' },
  max: { d: 'M2.500 6V2.500H6 M13.500 6V2.500H10 M2.500 10v3.500H6 M13.500 10v3.500H10' },
  restore: { d: 'M6 2.500V6H2.500 M10 2.500V6h3.500 M6 13.500V10H2.500 M10 13.500V10h3.500' },
  folder: { d: 'M1.5 4h4.5l1.5 1.5h7v7.5h-13z', color: '#c9a45c' },
  'folder-open': { d: 'M1.5 4h4.5l1.5 1.5h6v2 M1.5 13l2-5.5h12L13.5 13z', color: '#c9a45c' },
  lock: { d: 'M4.5 7.5h7v6h-7z M6 7.5V5.5a2 2 0 014 0v2', color: 'var(--text-dim)' },
  code: { d: `${PAGE} M7 8l-1.5 1.5L7 11 M10 8l1.5 1.5L10 11`, color: '#6aa3d8' },
  markdown: { d: `${PAGE} M6 12V8.5l1.5 1.5L9 8.5V12`, color: '#7aaed0' },
  text: { d: `${PAGE} M6 8.5h5 M6 10.5h5 M6 12.5h3`, color: '#a2a7b1' },
  table: { d: `${PAGE} M6 8h5 M6 10.5h5 M6 13h5 M8.5 8v5`, color: '#62b574' },
  pdf: { d: `${PAGE} M6 12.500V8.500h1.300a1.100 1.100 0 010 2.200H6`, color: '#d9695f' },
  document: { d: `${PAGE} M6 8h5 M6 10h5 M6 12h3`, color: '#5f93dc' },
  image: { d: 'M2 3h12v10H2z M2 11l3.500-3.500L9 11l2-2 3 3 M10.500 6a.8.8 0 100 .01', color: '#b58fd8' },
  config: { d: `${PAGE} M6 9h5 M6 12h5 M8 7.500v3 M9.500 10.500v3`, color: '#c9a24a' },
  secret: { d: 'M10.500 3.500a3 3 0 11-.01 0 M8.300 8.200L2.500 14 M4 12.500l1.500 1.500 M6 10.500l1.500 1.500', color: '#d98a5f' },
  file: { d: PAGE, color: 'var(--text-dim)' },
};

/**
 * Draw an icon.
 * @param {string} name a key of `ICONS`
 * @param {number} size width and height in pixels
 * @param {string} [extra] a class for the icon
 * @returns {SVGElement} the icon, which takes its color from `currentColor`
 */
export function icon(name, size, extra) {
  // a stroke drawing on a 16 by 16 grid
  const { d, color, fill } = ICONS[name];
  const svg = document.createElementNS(SVG_NS, 'svg');
  for (const [key, value] of Object.entries({
    width: size, height: size, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor',
    'stroke-width': '1.3', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true',
  })) svg.setAttribute(key, value);
  if (color) svg.style.color = color;
  if (fill) svg.setAttribute('fill', 'currentColor');
  if (extra) svg.setAttribute('class', extra);
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', d);
  svg.append(path);
  return svg;
}

/**
 * Draw the icons of every element with a `data-icon` (one name, or several separated by spaces) inside a root.
 * @param {ParentNode} root the document or a cloned template
 */
export function drawIcons(root) {
  for (const el of root.querySelectorAll('[data-icon]')) {
    const names = el.dataset.icon.split(' ');
    el.prepend(...names.map((name) => icon(name, 16, names.length > 1 ? `ico-${name}` : undefined)));
    el.removeAttribute('data-icon');
  }
}

// ---------------------------------------------------------------- focus, sheets and menus

// what can take the keyboard inside a sheet or a menu
const FOCUSABLE = 'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), '
  + '[tabindex]:not([tabindex="-1"]), a[href], summary';

/**
 * Keep Tab inside a container, as a modal sheet must: from the last control it goes back to the first, and back.
 * Call it from the container's keydown handler.
 * @param {HTMLElement} container the sheet
 * @param {KeyboardEvent} event the key
 */
export function trapFocus(container, event) {
  // only Tab moves out of a sheet; hidden controls do not count
  if (event.key !== 'Tab') return;
  const items = [...container.querySelectorAll(FOCUSABLE)].filter((item) => item.getClientRects().length > 0);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (event.shiftKey && (document.activeElement === first || !container.contains(document.activeElement))) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

/**
 * Open a modal sheet over the window: a head with its title and a close button, a body, and an optional foot.
 * Escape and a click on the scrim close it, Tab stays inside it, and the keyboard goes back where it was.
 * @param {Object} options `title`, `body` (nodes), `foot` (nodes), `className` (added to the sheet), `head` (false to
 *   leave the head out), `onClose` (called once, when the sheet closes)
 * @returns {{overlay: HTMLElement, sheet: HTMLElement, close: function(): void}} the sheet and the way to close it
 */
export function openSheet(options) {
  // the element that had the keyboard gets it back when the sheet closes
  const opener = document.activeElement;
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    overlay.remove();
    if (opener && opener.isConnected && typeof opener.focus === 'function') opener.focus();
    if (options.onClose) options.onClose();
  };

  // the head names the sheet, which is how a screen reader announces it
  const titleId = `sheet-title-${Date.now().toString(36)}`;
  const parts = [];
  if (options.head !== false) {
    parts.push(h('div', { class: 'sheet-head' }, [
      h('h2', { id: titleId, class: 'sheet-title', text: options.title }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', on: { click: close } }, [icon('close', 16)]),
    ]));
  }
  parts.push(...(options.body || []));
  if (options.foot) parts.push(h('div', { class: 'sheet-foot' }, options.foot));
  const sheet = h('div', {
    class: `sheet${options.className ? ` ${options.className}` : ''}`, role: 'dialog', 'aria-modal': 'true',
    ...(options.head !== false ? { 'aria-labelledby': titleId } : { 'aria-label': options.title }),
  }, parts);
  const overlay = h('div', { class: 'overlay' }, [sheet]);

  // Escape and the scrim close it; Tab stays inside it
  overlay.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else trapFocus(sheet, event);
  });
  overlay.addEventListener('mousedown', (event) => { if (event.target === overlay) close(); });
  document.body.append(overlay);
  return { overlay, sheet, close };
}

// the id of the one floating menu of the window
const MENU_ID = 'ctx-menu';

/**
 * Close the floating menu, if one is open.
 */
export function closeFloatingMenu() {
  const menu = document.getElementById(MENU_ID);
  if (menu) menu.remove();
}

/**
 * Open the floating menu: a list of `.ctx-item` buttons, separators and titles, or a search field over a list of
 * models. Only one is open at a time. It is kept inside the window, takes the keyboard on its active entry or else on
 * the first one, and answers to the arrows, Home, End and Escape.
 * @param {Array<HTMLElement>} items the entries
 * @param {Object} place `x` and `y` for the top left corner, or `above` (a rect: the menu opens above it) or `below`
 *   (a rect: the menu opens under it)
 * @param {Object} [options] `onEscape`, called after Escape closed the menu (to give the keyboard back), `className`,
 *   and `role` and `label` for a menu that is more than a list of commands
 * @returns {HTMLElement} the menu
 */
export function showFloatingMenu(items, place, options = {}) {
  // one menu at a time
  closeFloatingMenu();
  const menu = h('div', {
    id: MENU_ID, role: options.role || 'menu', class: options.className || '',
    ...(options.label ? { 'aria-label': options.label } : {}),
  }, items);
  document.body.append(menu);

  // the place asked for, kept inside the window
  const margin = 4;
  let left = place.x ?? (place.above || place.below).left;
  left = Math.min(left, window.innerWidth - menu.offsetWidth - margin);
  menu.style.left = `${Math.max(0, left)}px`;
  const lowest = window.innerHeight - menu.offsetHeight - margin;
  if (place.above) {
    // held by its bottom edge, so it stays on its button when its content changes
    menu.style.bottom = `${Math.max(0, Math.min(window.innerHeight - place.above.top + margin, lowest))}px`;
  } else {
    menu.style.top = `${Math.max(0, Math.min(place.y ?? place.below.bottom + 2, lowest))}px`;
  }

  // keyboard: arrows move between the enabled entries, Escape closes
  const entries = () => [...menu.querySelectorAll('.ctx-item:not(:disabled), .model-item, input')];
  (menu.querySelector('.ctx-item.active:not(:disabled)') || entries()[0])?.focus();
  menu.addEventListener('keydown', (event) => {
    const list = entries();
    const at = list.indexOf(document.activeElement);
    const moves = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: list.length - 1 };
    // in a search field Home and End move the cursor of the text
    const inText = event.target instanceof HTMLInputElement && (event.key === 'Home' || event.key === 'End');
    if (event.key in moves && list.length && !inText) {
      event.preventDefault();
      list[(moves[event.key] + list.length) % list.length].focus();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      closeFloatingMenu();
      if (options.onEscape) options.onEscape();
    } else if (event.key === 'Tab') {
      // a menu is not a stop of the Tab order: leaving it closes it
      closeFloatingMenu();
      if (options.onEscape) options.onEscape();
    }
  });
  return menu;
}

// ---------------------------------------------------------------- editor

// the language of a file, by its extension; plain text otherwise
const LANGUAGES = {
  py: python, json: json, jsonl: json, md: markdown, markdown: markdown,
  js: javascript, mjs: javascript, ts: () => javascript({ typescript: true }),
};

// the tokens of the app (base.css), so the editor matches the rest of the window
const THEME = EditorView.theme({
  '&': { height: '100%', backgroundColor: 'var(--bg-editor)', color: 'var(--text-bright)', fontSize: 'var(--file-size)' },
  '.cm-scroller': { fontFamily: 'var(--file-font)', lineHeight: 'var(--file-line)' },
  '.cm-content': { padding: '12px 0', caretColor: 'var(--accent)' },
  '.cm-gutters': { backgroundColor: 'var(--bg-editor)', color: 'var(--text-dim)', border: 'none' },
  '.cm-lineNumbers .cm-gutterElement': { padding: '0 10px 0 12px', minWidth: '32px' },
  '.cm-breakpoints': { cursor: 'pointer' },
  '.cm-breakpoints .cm-gutterElement': { width: '16px', paddingLeft: '4px' },
  '.cm-breakpoint-dot': {
    display: 'inline-block', width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--danger-text)',
  },
  '.cm-activeLine': { backgroundColor: 'var(--overlay-faint)' },
  '.cm-activeLineGutter': { backgroundColor: 'transparent', color: 'var(--text-bright)' },
  '&.cm-focused .cm-cursor': { borderLeftColor: 'var(--accent)' },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection': { backgroundColor: 'var(--selection) !important' },
  '.cm-selectionMatch': { backgroundColor: 'var(--overlay)' },
  '.cm-searchMatch': { backgroundColor: 'var(--accent-tint)', outline: '1px solid var(--accent)' },
  '.cm-panels': { backgroundColor: 'var(--bg-sunken)', color: 'var(--text)' },
  '.cm-panels.cm-panels-top': { borderBottom: '1px solid var(--border)' },
  '.cm-panel input, .cm-panel button': { fontSize: 'var(--fs-meta)' },
  '&.cm-focused': { outline: 'none' },
}, { dark: true });

// a quiet syntax palette
const HIGHLIGHT = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword, tags.controlKeyword], color: '#c792ea' },
  { tag: [tags.string, tags.special(tags.string)], color: '#a5d6a7' },
  { tag: [tags.number, tags.bool, tags.null], color: '#f6c177' },
  { tag: [tags.comment, tags.lineComment, tags.blockComment], color: '#7f848e', fontStyle: 'italic' },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName)], color: '#82aaff' },
  { tag: [tags.propertyName, tags.attributeName], color: '#89ddff' },
  { tag: [tags.typeName, tags.className], color: '#ffcb6b' },
  { tag: tags.heading, color: '#b4a9ff', fontWeight: '600' },
  { tag: tags.emphasis, fontStyle: 'italic' },
  { tag: tags.strong, fontWeight: '600' },
  { tag: tags.link, color: '#82aaff', textDecoration: 'underline' },
  { tag: tags.monospace, color: '#a5d6a7' },
]);

/**
 * The language support for a file.
 * @param {string} path the file
 * @returns {Array} the extension, or none
 */
function languageFor(path) {
  const make = LANGUAGES[(path.split('.').pop() || '').toLowerCase()];
  return make ? [make()] : [];
}

/**
 * The extensions both views share.
 * @returns {Array} the extensions
 */
function common() {
  return [
    lineNumbers(), highlightActiveLineGutter(), highlightSpecialChars(), drawSelection(), highlightActiveLine(),
    syntaxHighlighting(HIGHLIGHT), bracketMatching(), highlightSelectionMatches(), search({ top: true }),
    keymap.of([...searchKeymap, ...defaultKeymap]), THEME,
  ];
}

// Files of prose, whose long lines wrap in the editor.
const PROSE_PATTERN = /\.(md|markdown|txt|rst|text)$/i;

/**
 * Measure the text of every editor again, after its font or its size changed.
 */
export function remeasureEditors() {
  // CodeMirror keeps the height of a line, and does not see a change of the CSS variables
  for (const el of document.querySelectorAll('.cm-editor')) EditorView.findFromDOM(el)?.requestMeasure();
}

// ---------------------------------------------------------------- breakpoints

// The lines where the debugger stops, by file, counted from 1. They outlive the editor state of their file.
const stops = new Map();

// the dot in the margin
const stopMarker = new (class extends GutterMarker {
  toDOM() { return h('span', { class: 'cm-breakpoint-dot', title: 'Breakpoint' }); }
})();

// set or remove the breakpoint of the line starting at a position
const toggleStop = StateEffect.define();

// the breakpoints of one editor state: they move with their lines while the text is edited
const stopField = StateField.define({
  create: () => RangeSet.empty,
  update(set, transaction) {
    let next = set.map(transaction.changes);
    for (const effect of transaction.effects) {
      if (!effect.is(toggleStop)) continue;
      let found = false;
      next.between(effect.value, effect.value, () => { found = true; });
      next = next.update(found
        ? { filter: (from) => from !== effect.value }
        : { add: [stopMarker.range(effect.value)] });
    }
    return next;
  },
});

/**
 * The extensions that show and toggle the breakpoints of a Python file.
 * @param {string} path the file
 * @param {string} text its text
 * @returns {Array} the extensions
 */
function breakpointExtensions(path, text) {
  // the lines kept for this file are marked again in the new state
  const lines = text.split('\n');
  const starts = [0];
  for (const line of lines) starts.push(starts[starts.length - 1] + line.length + 1);
  const kept = [...(stops.get(path) || [])].filter((number) => number <= lines.length).sort((a, b) => a - b);
  return [
    stopField.init(() => RangeSet.of(kept.map((number) => stopMarker.range(starts[number - 1])))),
    gutter({
      class: 'cm-breakpoints',
      markers: (view) => view.state.field(stopField),
      initialSpacer: () => stopMarker,
      domEventHandlers: {
        mousedown(view, line) { view.dispatch({ effects: toggleStop.of(line.from) }); return true; },
      },
    }),
  ];
}

/**
 * Keep the breakpoints of a file as its editor state has them now.
 * @param {string} path the file
 * @param {EditorState} state its state
 */
function keepStops(path, state) {
  const set = state.field(stopField, false);
  if (!set) return;
  const lines = new Set();
  for (const cursor = set.iter(); cursor.value; cursor.next()) lines.add(state.doc.lineAt(cursor.from).number);
  if (lines.size) stops.set(path, lines);
  else stops.delete(path);
}

/**
 * The breakpoints of every file.
 * @returns {Object} the lines, by path
 */
export function breakpoints() {
  return Object.fromEntries([...stops].map(([path, lines]) => [path, [...lines]]));
}

/**
 * Create the editor of the real files: one editor state per open file, so each keeps its own undo history.
 * @param {HTMLElement} parent where it is drawn
 * @param {function(string, string): void} onChange called with the path and the new text after each edit
 * @returns {Object} `show(path, text, readOnly)`, `forget(path)`, `command(name)`, `focus()`
 */
export function createEditor(parent, onChange) {
  // the read-only switch can change without losing the history
  const states = new Map();
  const readOnly = new Compartment();
  let current = '';
  const view = new EditorView({
    parent,
    dispatchTransactions(transactions) {
      view.update(transactions);
      states.set(current, view.state);
      keepStops(current, view.state);
      if (transactions.some((transaction) => transaction.docChanged)) onChange(current, view.state.doc.toString());
    },
  });

  /**
   * Build a new state for a file.
   * @param {string} path the file
   * @param {string} text its text
   * @param {boolean} locked true if it cannot be edited
   * @returns {EditorState} the state
   */
  function fresh(path, text, locked) {
    // Tab indents, except right after Escape: then it leaves the editor, so a keyboard user is never trapped in it
    let tabLeaves = false;
    const tabKeys = [
      { key: 'Escape', run: () => { tabLeaves = true; return false; } },
      { key: 'Tab', run: (view) => (tabLeaves ? false : indentMore(view)), shift: (view) => (tabLeaves ? false : indentLess(view)) },
    ];
    const forgetEscape = EditorView.domEventHandlers({
      keydown(event) { if (!['Escape', 'Tab', 'Shift'].includes(event.key)) tabLeaves = false; },
    });
    return EditorState.create({
      doc: text,
      extensions: [
        // the margin of the breakpoints comes before the line numbers
        ...(/\.py$/i.test(path) ? breakpointExtensions(path, text) : []),
        common(), history(), indentOnInput(), keymap.of([...historyKeymap, ...tabKeys]), forgetEscape, languageFor(path),
        readOnly.of(EditorState.readOnly.of(locked)), EditorView.editable.of(true),
        // notes and documents wrap their long lines, like the view of the model; code keeps one line per line
        ...(PROSE_PATTERN.test(path) ? [EditorView.lineWrapping] : []),
      ],
    });
  }

  return {
    /**
     * Show a file. Its state is kept; a text that changed on disk replaces it.
     * @param {string} path the file
     * @param {string} text the text the app holds for it
     * @param {boolean} locked true if it cannot be edited
     */
    show(path, text, locked) {
      // the file on screen with the same text, as after a save, only changes its lock and stays where it is
      let state = states.get(path);
      const lock = readOnly.reconfigure(EditorState.readOnly.of(locked));
      if (path === current && state && state.doc.toString() === text) {
        view.dispatch({ effects: lock });
        return;
      }
      if (!state || state.doc.toString() !== text) state = fresh(path, text, locked);
      else state = state.update({ effects: lock }).state;
      states.set(path, state);
      current = path;
      view.setState(state);
    },
    /**
     * Drop the state of a closed file.
     * @param {string} path the file
     */
    forget(path) { states.delete(path); },
    /**
     * Put the cursor at the start of a line and scroll it into the middle of the editor.
     * @param {number} number the line, counted from 1
     */
    goToLine(number) {
      const line = view.state.doc.line(Math.min(Math.max(1, number), view.state.doc.lines));
      view.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: 'center' }) });
      view.focus();
    },
    /**
     * Run a command of the Edit and Run menus on the file shown.
     * @param {string} name `undo`, `redo`, `cut`, `copy`, `paste`, `selectAll`, `find`, `comment` or `breakpoint`
     * @returns {Promise<boolean>} false when the clipboard cannot be read from the menu
     */
    async command(name) {
      // the keyboard goes back to the text, where the commands of the clipboard act
      view.focus();
      const commands = { undo, redo, selectAll, find: openSearchPanel, comment: toggleComment };
      if (commands[name]) commands[name](view);
      else if (name === 'breakpoint') {
        view.dispatch({ effects: toggleStop.of(view.state.doc.lineAt(view.state.selection.main.head).from) });
      } else if (name === 'cut' || name === 'copy') document.execCommand(name);
      else if (name === 'paste' && !view.state.readOnly) {
        try {
          const text = await navigator.clipboard.readText();
          view.dispatch(view.state.replaceSelection(text), { userEvent: 'input.paste' });
        } catch {
          return false;
        }
      }
      return true;
    },
    /** Give the keyboard to the editor. */
    focus() { view.focus(); },
  };
}

/**
 * Create the read-only view of what the model receives: each masked value is shown as its placeholder, colored by
 * level, with the original only in its tooltip.
 * @param {HTMLElement} parent where it is drawn
 * @returns {Object} `show(path, text, marks)`, where marks are `{from, to, level, title}`
 */
export function createModelView(parent) {
  // a plain read-only view; the marks are rebuilt at each change
  const view = new EditorView({ parent });
  return {
    show(path, text, marks) {
      const builder = new RangeSetBuilder();
      for (const mark of marks) {
        builder.add(mark.from, mark.to, Decoration.mark({
          class: `mask lv${mark.level}`, attributes: { title: mark.title },
        }));
      }
      view.setState(EditorState.create({
        doc: text,
        extensions: [
          common(), languageFor(path), EditorState.readOnly.of(true), EditorView.lineWrapping,
          EditorView.decorations.of(builder.finish()),
        ],
      }));
    },
  };
}

// ---------------------------------------------------------------- terminal

// what the keys of a Mac do in a shell, sent as the codes a shell knows, like in the terminal of VS Code: to the start
// and the end of the line, delete the line, and one word back and forward
const MAC_KEYS = {
  'meta ArrowLeft': '\x01', 'meta ArrowRight': '\x05', 'meta Backspace': '\x15',
  'alt ArrowLeft': '\x1bb', 'alt ArrowRight': '\x1bf',
};

/**
 * Create the terminal emulator. The shell itself runs in Python; this only draws it and sends the keys.
 * @param {HTMLElement} parent where it is drawn
 * @param {function(string): void} onData called with the keys the user types
 * @param {function(number, number): void} onResize called with the new columns and rows
 * @returns {Object} `write(text)`, `fit()`, `focus()`, `size()`
 */
export function createTerminal(parent, onData, onResize) {
  // the terminal draws on a canvas, so the tokens of the app are read once as values; the ANSI palette is its own
  const tokens = getComputedStyle(document.documentElement);
  const token = (name, fallback) => tokens.getPropertyValue(name).trim() || fallback;
  const terminal = new Terminal({
    fontFamily: token('--mono', 'ui-monospace, Menlo, monospace'),
    fontSize: 12,
    lineHeight: 1.2,
    cursorBlink: !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    scrollback: 5000,
    // Option types characters, as on the keyboards where it is the only way to write @ # [ ] { }
    macOptionIsMeta: false,
    theme: {
      background: token('--bg-term', '#17181b'), foreground: token('--text', '#d4d6db'),
      cursor: token('--accent', '#b4a9ff'), selectionBackground: token('--selection', '#3d3a6b'),
      black: '#1a1b1e', red: '#ff7b72', green: '#7ee787', yellow: '#e3c04d', blue: '#82aaff', magenta: '#c792ea',
      cyan: '#89ddff', white: '#d4d6db', brightBlack: '#9aa0ab', brightWhite: '#ffffff',
    },
  });
  const fit = new FitAddon();
  terminal.loadAddon(fit);
  terminal.open(parent);
  terminal.onData(onData);

  // the keys the emulator would leave out, or send as codes the shell prints as text
  terminal.attachCustomKeyEventHandler((event) => {
    if (event.type !== 'keydown' || event.ctrlKey || event.shiftKey || event.metaKey === event.altKey) return true;
    const name = `${event.metaKey ? 'meta' : 'alt'} ${event.key}`;
    const clear = name === 'meta k';
    if (!clear && !(name in MAC_KEYS)) return true;
    event.preventDefault();
    event.stopPropagation();
    if (clear) terminal.clear();
    else terminal.input(MAC_KEYS[name]);
    return false;
  });
  terminal.onResize(({ cols, rows }) => onResize(cols, rows));

  // follow the size of the panel; a hidden panel has no size and is left alone
  const refit = () => {
    if (parent.offsetWidth > 0 && parent.offsetHeight > 0) fit.fit();
  };
  new ResizeObserver(refit).observe(parent);
  return {
    write(text) { terminal.write(text); },
    fit: refit,
    focus() { terminal.focus(); },
    size() { return { cols: terminal.cols, rows: terminal.rows }; },
  };
}
