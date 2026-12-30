/**
 * Ombria desktop app: the window side.
 *
 * Plain JavaScript, no build step and no network. Everything the window knows comes from the Python API
 * (`window.pywebview.api`). Text that comes from files, the model or commands is only ever inserted with
 * `textContent`, never as HTML.
 */
import { renderMarkdown } from './markdown.js';
import {
  breakpoints, clear, closeFloatingMenu, createEditor, createModelView, createTerminal, drawIcons, h, icon, openSheet, pressable, remeasureEditors,
  showFloatingMenu, trapFocus,
} from './widgets.js';
import { createWalkthrough } from './walkthrough.js';
import { createLanes } from './flowview.js';
import { createTableView } from './tableview.js';
import { createViewer } from './viewer.js';

(function () {
  'use strict';

  // the name and meaning of each data level, loaded once from Python (`levels`): the only source of both
  const LEVELS = {};
  // above this many prompt tokens the context counter turns into a warning
  const CONTEXT_WARNING = 60000;
  // the part of the model's context after which the counter warns, when the model's limit is known
  const CONTEXT_WARNING_SHARE = 0.7;
  // what the chat on screen has cost, the context limit of the model and the stats of the last answer
  const meter = { cost: 0, limit: null, limitFor: '', meta: {} };
  // under this height the window is short: the terminal starts smaller, so the chat keeps room
  const SHORT_WINDOW_PIXELS = 700;
  // a level group of the model view lists at most this many files
  const MAX_LISTED_FILES = 200;
  // what the letter of a changed file means
  const STATE_WORDS = { M: 'modified', A: 'added', D: 'deleted', R: 'renamed', U: 'conflict', '?': 'untracked' };
  const SOURCE_LABELS = { 'default-glob': 'credentials file', format: 'format', default: 'default', manual: 'set by you' };
  const POLL_MILLISECONDS = 300;
  const VIEW_DEBOUNCE_MILLISECONDS = 300;
  const ANALYSIS_POLL_MILLISECONDS = 1000;
  // how long the polling loops get to finish their last call before the folder is closed
  const CLOSE_SETTLE_MILLISECONDS = 400;
  const INDENT = 8;
  const TERM_POLL_MILLISECONDS = 40;
  const TERM_IDLE_MILLISECONDS = 250;
  const TERM_SETTLE_MILLISECONDS = 800;
  const STICK_PIXELS = 40;
  const LAYOUT_KEY = 'ombria.layout';
  const LEVEL_FOLDED_KEY = 'ombria.levelFolded';
  // each splitter: the CSS variable it sets, its default, its bounds and which side grows when dragging
  const SASHES = {
    'sash-explorer': { variable: '--explorer-w', size: 250, min: 160, max: 600, axis: 'x', sign: 1 },
  };

  // everything the window remembers
  const state = {
    sidebar: 'files',
    git: null,
    gitMessage: '',
    gitNote: '',
    searchOptions: { case: false, regex: false },
    // the choices of the window that Python keeps between runs; the walkthrough opens at startup until turned off
    preferences: {
      show_walkthrough: true, file_font: 'system', file_font_size: 13, table_on_open: true, freeze_first_column: false,
    },
    // the column widths the user chose, by table; Python keeps them
    widths: {},
    project: '',
    model: '',
    // the reasoning effort in use, empty for the model default, and the efforts the active provider accepts
    effort: '', efforts: [],
    tree: null,
    nodes: new Map(),
    expanded: new Map(),
    visible: [],
    selected: '',
    // the other rows marked with the selected one, to set their level together
    marked: new Set(),
    tabs: [],
    view: false,
    // whether csv and tsv files are shown as a table instead of their text; it starts from the preferences
    table: false,
    viewTimer: 0,
    // the last message sent, for the button that tries a failed turn again
    lastMessage: '',
    // true when the terminal is shown because the person asked for it, so it takes the keyboard
    focusTerminal: false,
    busy: false,
    // true while the folder is being closed: the polling loops stop
    closing: false,
    toolCards: new Map(),
    // the questions still waiting for an answer: each function locks its card when the turn ends without one
    openQuestions: new Set(),
    replaying: false,
    workingText: '',
    steps: null,
    results: [],
    stepCount: 0,
    workingSince: 0,
    workingTimer: 0,
    editor: null,
    modelView: null,
    terminal: null,
    terms: new Map(),
    terminalCount: 1,
    activeTerm: null,
    termTyped: false,
    // the terminal of the Run menu, the file it last ran, and whether it last started the debugger
    runTerm: null,
    runPath: null,
    runDebug: false,
    chatViews: new Map(),
    liveView: 'chat',
    chatCount: 1,
  };

  /**
   * Find an element by id.
   * @param {string} id the id
   * @returns {HTMLElement} the element
   */
  function $(id) {
    return document.getElementById(id);
  }

  /**
   * Call a method of the Python API.
   * @param {string} method the name of the method
   * @param {...*} args the arguments
   * @returns {Promise<*>} the result; an `{error}` object when the call failed
   */
  async function call(method, ...args) {
    // a failure of the bridge itself is turned into the same shape as a failure of the API
    try {
      return await window.pywebview.api[method](...args);
    } catch (error) {
      return { error: String(error) };
    }
  }

  /**
   * Write an error of the page in the log of the app, so a broken window can be diagnosed from the log alone.
   * Before the bridge to Python is ready, the report waits for it.
   * @param {string} message what went wrong
   * @param {string} where the file, line and column, or the stack
   */
  function reportPageError(message, where) {
    const send = () => call('report_page_error', String(message).slice(0, 500), String(where || '').slice(0, 2000));
    if (window.pywebview && window.pywebview.api) send();
    else window.addEventListener('pywebviewready', send, { once: true });
  }
  window.addEventListener('error', (event) => {
    reportPageError(event.message, event.error && event.error.stack ? event.error.stack : `${event.filename}:${event.lineno}:${event.colno}`);
  });
  window.addEventListener('unhandledrejection', (event) => {
    const reason = event.reason;
    reportPageError(reason && reason.message ? reason.message : String(reason), reason && reason.stack ? reason.stack : '');
  });

  /**
   * Show a failed API call as an error card in the chat.
   * @param {*} result the result of `call`
   * @returns {boolean} true when the result is an error
   */
  function failed(result) {
    // the message is shown on screen whatever view is open, and kept in the chat log
    if (result && result.error) {
      showNotice(result.error);
      addChat(errorCard(result.error));
      return true;
    }
    return false;
  }

  // how long a notice stays, and the timer that hides it
  const NOTICE_MILLISECONDS = 8000;
  // a message with something to do needs more time to be read and used
  const ACTION_NOTICE_MILLISECONDS = 20000;
  let noticeTimer = 0;

  /**
   * Show a message at the top right for a few seconds. A new message replaces the one on screen.
   * @param {string} text the message
   * @param {Object} [action] something the user has to do, as `label` and `run`: the message is then calm, not an
   *   error, and it stays longer
   */
  function showNotice(text, action = null) {
    $('notice-text').textContent = text;
    $('notice').hidden = false;
    $('notice').classList.toggle('info', Boolean(action));
    const button = $('notice-action');
    button.hidden = !action;
    button.textContent = action ? action.label : '';
    button.onclick = action ? () => { hideNotice(); action.run(); } : null;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(hideNotice, action ? ACTION_NOTICE_MILLISECONDS : NOTICE_MILLISECONDS);
  }

  /**
   * Hide the message.
   */
  function hideNotice() {
    clearTimeout(noticeTimer);
    $('notice').hidden = true;
  }

  /**
   * The name of a level, for example `Masked`.
   * @param {number} level the level, 1 to 4
   * @returns {string} the name, empty until the levels are loaded
   */
  function levelName(level) {
    return (LEVELS[level] || {}).name || '';
  }

  /**
   * The text of a level on a tooltip or in a list, for example `3 Masked`.
   * @param {number} level the level, 1 to 4
   * @returns {string} the number and the name
   */
  function levelLabel(level) {
    return `${level} ${levelName(level)}`.trim();
  }

  /**
   * The level of a path, from the tree.
   * @param {string} path the path
   * @returns {number} the level, 4 when unknown
   */
  function levelOf(path) {
    const node = state.nodes.get(path);
    return node ? node.level : 4;
  }

  // ---------------------------------------------------------------- project tree

  // the last tree drawn, to tell whether the folder changed on the disk
  let treeDrawn = '';

  /**
   * Load the tree from Python and draw everything that depends on it.
   * @param {boolean} [onlyChanged] a check in the background: draw only a tree that differs, and say nothing on failure
   */
  async function loadTree(onlyChanged = false) {
    // index the nodes by path
    const root = await call('tree');
    if (root.error) {
      if (!onlyChanged) addChat(errorCard(root.error));
      return;
    }
    // a redraw replaces every row, and a click that falls on it is lost
    const drawn = JSON.stringify(root);
    if (onlyChanged && drawn === treeDrawn) return;
    treeDrawn = drawn;
    state.tree = root;
    state.nodes = new Map();
    (function walk(node) {
      for (const child of node.children || []) {
        state.nodes.set(child.path, child);
        walk(child);
      }
    })(root);

    // the tabs show the new levels
    for (const tab of state.tabs) {
      const node = state.nodes.get(tab.path);
      if (node) Object.assign(tab, { level: node.level, source: node.source, locked: node.locked });
    }
    renderTree();
    renderLevelSetter();
    renderTabs();
    renderBanner();
    if (isShownView('welcome')) walkthrough.render();
  }

  /**
   * Say where the level of a node comes from.
   * @param {Object} node the node of the tree
   * @returns {string} for example `set by you` or `automatic (format)`
   */
  function sourceText(node) {
    // a manual choice and a locked file have their own words, the rest is automatic
    if (node.locked) return SOURCE_LABELS['default-glob'];
    if (node.source === 'manual') return SOURCE_LABELS.manual;
    return `Automatic, from the ${SOURCE_LABELS[node.source] || node.source}: you have not chosen it`;
  }

  // ---- icons: the set is drawn by widgets.js; a file gets the icon of its kind, by extension

  const EXTENSION_ICONS = {
    code: 'py js mjs cjs ts tsx jsx sh bash zsh html htm css scss rs go java c cpp h hpp rb php sql swift kt lua',
    markdown: 'md markdown mdx rst',
    text: 'txt log',
    table: 'csv tsv xlsx xls ods',
    pdf: 'pdf',
    document: 'doc docx odt rtf eml msg pptx ppt',
    image: 'png jpg jpeg gif svg webp heic bmp ico',
    config: 'json toml yaml yml ini cfg conf xml lock plist',
  };

  /**
   * Choose the icon of a node from its kind and extension.
   * @param {Object} node the node of the tree
   * @param {boolean} open whether a folder is expanded
   * @returns {string} a key of `ICONS`
   */
  function iconName(node, open) {
    // folders open and close; secret files get a key; the others go by extension
    if (node.is_dir) return open ? 'folder-open' : 'folder';
    if (node.locked) return 'secret';
    const extension = extensionOf(node.name);
    const group = Object.keys(EXTENSION_ICONS).find((key) => EXTENSION_ICONS[key].split(' ').includes(extension));
    return group || 'file';
  }

  /**
   * Whether a folder is expanded: the choice of the user, else only the top level folders are open, not those of secrets.
   * @param {Object} node the folder
   * @param {number} depth how deep it is, 0 for the top level
   * @returns {boolean} true when expanded
   */
  function isExpanded(node, depth) {
    return state.expanded.has(node.path) ? state.expanded.get(node.path) : depth === 0 && !node.locked;
  }

  /**
   * Draw the file tree like an editor explorer: icons, indent guides and a level badge on files.
   */
  function renderTree() {
    // list the visible rows in order, parents before children, as Python sorted them
    const container = $('tree');
    clear(container);
    state.visible = [];
    (function walk(node, depth, parent) {
      for (const child of node.children || []) {
        state.visible.push({ node: child, depth, parent });
        if (child.is_dir && isExpanded(child, depth)) walk(child, depth + 1, child);
      }
    })(state.tree, 0, null);

    // one row each, then the note about what was cut
    for (const item of state.visible) container.append(treeRow(item.node, item.depth));
    if (state.tree.more > 0) {
      container.append(h('div', { class: 'tree-more', text: `… ${state.tree.more} more entries not shown` }));
    }
    const selected = container.querySelector('.row.selected');
    if (selected) selected.scrollIntoView({ block: 'nearest' });
  }

  /**
   * Build the row of one file or folder.
   * @param {Object} node the node of the tree
   * @param {number} depth how deep it is
   * @returns {HTMLElement} the row
   */
  function treeRow(node, depth) {
    // indent guides, one line for each folder above this row
    const open = node.is_dir && isExpanded(node, depth);
    const children = Array.from({ length: depth }, (_, level) => h('span', {
      class: 'guide', 'aria-hidden': 'true', style: `left:${level * INDENT + 8}px`,
    }));

    // the chevron belongs to folders only; files keep the space so the icons line up
    const twistie = h('span', { class: `twistie${open ? ' open' : ''}`, 'aria-hidden': 'true' });
    if (node.is_dir) twistie.append(icon('chevron', 16));
    children.push(twistie, h('span', { class: 'icon', 'aria-hidden': 'true' }, [icon(iconName(node, open), 16)]));
    children.push(h('span', { class: 'name', text: node.name }));

    const folder = node.is_dir ? node.path : node.path.split('/').slice(0, -1).join('/');

    // a file shows its level, a folder only the mark of its own rule or its lock
    const attrs = {
      class: `row${selection().includes(node) ? ' selected' : ''}`, role: 'treeitem', 'aria-level': String(depth + 1),
      'aria-selected': String(selection().includes(node)),
      style: `padding-left:${depth * INDENT}px`,
      on: {
        click: (event) => {
          if (event.shiftKey) markRange(node);
          else if (event.metaKey || event.ctrlKey) toggleMark(node);
          // one click previews a file, a second one soon after keeps it open; a folder toggles at every click
          else pickNode(node, depth, node.is_dir || !clickedTwice(`row:${node.path}`));
        },
        contextmenu: (event) => rowMenu(event, node, depth),
        dragstart: (event) => {
          // a marked group is dragged together, any other row alone
          draggedNodes = selection().includes(node) ? selection() : [node];
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData(TREE_DRAG_TYPE, node.path);
        },
        // a file stands for the folder that holds it
        dragover: (event) => dropOnTree(event, folder),
        dragleave: (event) => event.currentTarget.classList.remove('drop-into'),
        drop: (event) => dropOnTree(event, folder),
      },
      draggable: 'true',
    };
    if (node.is_dir) attrs['aria-expanded'] = String(open);
    if (!node.is_dir) {
      const automatic = node.source === 'format' || node.source === 'default';
      // a level 1 script is not given to the model, so it carries no mark
      const isTool = node.tool && node.tool !== 'no' && node.level !== 1;
      if (isTool) children.push(h('span', { class: `tool-mark ${node.tool}`, text: node.tool === 'internet' ? 'tool · web' : 'tool' }));
      children.push(h('span', { class: `badge lv${node.level}${automatic ? ' auto' : ''}`, text: String(node.level) }));
      attrs.title = `${levelName(node.level)} · ${sourceText(node)}${isTool ? `\n${TOOL_MODES[node.tool].label}. ${TOOL_MODES[node.tool].meaning}` : ''}`;
    } else {
      // a folder shows a level only when every file below it has that same level
      const shared = folderLevel(node);
      if (shared) {
        children.push(h('span', { class: `badge lv${shared} folder`, text: String(shared) }));
        attrs.title = node.locked ? 'Secrets folder: the model can never read it' : `Every file inside: ${levelName(shared)}`;
      }
    }
    return h('div', attrs, children);
  }


  /**
   * The entries the level applies to: the marked rows when the selected one is among them, else the selected one.
   * @returns {Object[]} the nodes of the tree
   */
  function selection() {
    const paths = state.marked.has(state.selected) ? [...state.marked] : [state.selected];
    return paths.map((path) => state.nodes.get(path)).filter(Boolean);
  }

  /**
   * Mark these rows, with one of them as the selected one, and draw them.
   * @param {string[]} paths the marked rows
   * @param {string} selected the one that has the keyboard
   */
  function mark(paths, selected) {
    state.marked = new Set(paths);
    state.selected = selected;
    $('tree').focus();
    renderTree();
    renderLevelSetter();
  }

  /**
   * Add a row to the marked ones, or take it out (Cmd or Ctrl and click).
   * @param {Object} node the node of the row
   */
  function toggleMark(node) {
    const paths = new Set(selection().map((item) => item.path));
    if (!paths.delete(node.path)) paths.add(node.path);
    mark([...paths], paths.has(node.path) ? node.path : [...paths].pop() || '');
  }

  /**
   * Mark every visible row from the first of the range to this one (Shift and click, or Shift and the arrows).
   * @param {Object} node the node that ends the range
   */
  function markRange(node) {
    const paths = state.visible.map((item) => item.node.path);
    // the range starts where it started before, or at the selected row
    const anchor = state.marked.has(state.selected) && paths.includes(state.anchor) ? state.anchor : state.selected;
    const from = Math.max(0, paths.indexOf(anchor));
    const to = paths.indexOf(node.path);
    state.anchor = paths[from];
    mark(paths.slice(Math.min(from, to), Math.max(from, to) + 1), node.path);
  }

  /**
   * Find the level that every file below a folder shares, going down the whole tree.
   * @param {Object} node a folder of the tree
   * @returns {number|null} the shared level, or null when the files differ or there are none
   */
  function folderLevel(node) {
    // a secrets folder is hidden as a whole; the answer is kept on the node
    if (node.locked) return 1;
    if (node.sharedLevel !== undefined) return node.sharedLevel;
    let shared = null;
    for (const child of node.children || []) {
      const level = child.is_dir ? folderLevel(child) : child.level;
      if (level === null || (shared !== null && level !== shared)) {
        shared = null;
        break;
      }
      shared = level;
    }
    node.sharedLevel = (node.children || []).length ? shared : null;
    return node.sharedLevel;
  }

  /**
   * Ask the user for a name or a confirmation in a small dialog; `window.prompt` is not available in the window.
   * @param {string} title the question
   * @param {Object} options `value` to ask for text, `ok` for the button, `danger` for a destructive action,
   *   `other` for the label of a second choice
   * @returns {Promise<string|boolean|null>} the text, true for a confirmation, `other` for the second choice, or null when cancelled
   */
  function askDialog(title, options = {}) {
    return new Promise((resolve) => {
      // the answer is given once: by a button, by Enter, or null when the sheet is closed another way
      let answer = null;
      const input = options.value !== undefined ? h('input', { type: 'text', class: 'field-input', 'aria-label': title }) : null;
      if (input) input.value = options.value;
      const finish = (result) => { answer = result; dialog.close(); };
      const ok = h('button', { class: options.danger ? 'danger-btn' : 'primary-btn', type: 'button', text: options.ok || 'OK',
        on: { click: () => finish(input ? input.value.trim() || null : true) } });
      const cancel = h('button', { class: 'ghost-btn', type: 'button', text: 'Cancel', on: { click: () => finish(null) } });
      const dialog = openSheet({
        title, head: false, className: 'dialog',
        body: [h('div', { class: 'sheet-body' }, [
          h('div', { class: 'dialog-title', text: title }),
          options.text ? h('div', { class: 'hint', text: options.text }) : '',
          input || '',
        ])],
        foot: [cancel, options.other ? h('button', { class: 'ghost-btn', type: 'button', text: options.other, on: { click: () => finish('other') } }) : '', ok].filter(Boolean),
        onClose: () => resolve(answer),
      });
      dialog.overlay.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && event.target.tagName !== 'BUTTON') { event.preventDefault(); ok.click(); }
      });
      (input || ok).focus();
      if (input) input.select();
    });
  }

  /**
   * Create a file or a folder next to the selected entry, or inside it when it is a folder.
   * @param {Object} node the entry the menu was opened on
   * @param {boolean} isDir true for a folder
   */
  async function createEntry(node, isDir) {
    const folder = node.is_dir ? node.path : node.path.split('/').slice(0, -1).join('/');
    const name = await askDialog(isDir ? 'New folder' : 'New file', { value: '', ok: 'Create' });
    if (!name) return;
    const result = await call('create_entry', folder ? `${folder}/${name}` : name, isDir);
    if (failed(result)) return;
    if (folder) state.expanded.set(folder, true);
    await loadTree();
    state.selected = result.path;
    if (!isDir) await openTab(result.path);
    renderTree();
    renderLevelSetter();
  }

  /**
   * Rename an entry, keeping open tabs and the chosen level in step.
   * @param {Object} node the entry
   */
  async function renameEntry(node) {
    const name = await askDialog(`Rename ${node.name}`, { value: node.name, ok: 'Rename' });
    if (!name || name === node.name) return;
    const result = await call('rename_entry', node.path, name);
    if (failed(result)) return;

    // an open tab of the old path is closed; the file can be opened again from the tree
    for (const tab of state.tabs.filter((item) => item.path === node.path || item.path.startsWith(`${node.path}/`))) closeTab(tab.path);
    await loadTree();
    state.selected = result.path;
    renderTree();
    renderLevelSetter();
  }

  /**
   * Move entries into a folder, asking again for the ones that would become more open to the model.
   * @param {Object[]} nodes the entries
   * @param {string} folder the destination, empty for the project folder
   */
  async function moveEntries(nodes, folder) {
    // an entry inside another one of the group moves with it, and one already there stays
    const paths = nodes.map((node) => node.path);
    const moving = nodes.filter((node) => !paths.some((path) => node.path.startsWith(`${path}/`))
      && node.path.split('/').slice(0, -1).join('/') !== folder);
    let moved = null;
    for (const node of moving) {
      let result = await call('move_entry', node.path, folder);
      if (result.opens) {
        const sure = await askDialog(`Move ${node.name}?`, {
          text: `There, ${result.opens === 1 ? '1 item' : `${result.opens} items`} would be more open than now: the model would see more, or could change it. A level or a protection set on a parent folder does not follow.`,
          ok: 'Move anyway', danger: true,
        });
        if (!sure) continue;
        result = await call('move_entry', node.path, folder, true);
      }
      if (failed(result)) break;
      moved = result.path;

      // an open tab of the old path is closed; the file can be opened again from the tree
      for (const tab of state.tabs.filter((item) => item.path === node.path || item.path.startsWith(`${node.path}/`))) closeTab(tab.path);
    }
    if (!moved) return;
    if (folder) state.expanded.set(folder, true);
    state.marked.clear();
    await loadTree();
    state.selected = moved;
    renderTree();
    renderLevelSetter();
  }

  /**
   * Ask for the destination folder of the entries and move them there.
   * @param {Object[]} nodes the entries
   */
  async function moveDialog(nodes) {
    // start from the folder of the first entry, so only the difference has to be typed
    const current = nodes[0].path.split('/').slice(0, -1).join('/');
    const title = nodes.length > 1 ? `Move ${nodes.length} items to folder` : `Move ${nodes[0].name} to folder`;
    const folder = await askDialog(title, { value: current || '.', ok: 'Move', text: 'A folder of the project; “.” is the project folder itself.' });
    if (!folder) return;
    const clean = folder.replace(/^\/+|\/+$/g, '');
    await moveEntries(nodes, clean === '.' ? '' : clean);
  }

  /**
   * Let a row, or the empty part of the tree, take the dragged entries.
   * @param {DragEvent} event the dragover or the drop
   * @param {string} folder the folder the entries would go into
   */
  function dropOnTree(event, folder) {
    // only rows of this tree, not tabs or files from outside
    if (!event.dataTransfer.types.includes(TREE_DRAG_TYPE)) return;
    event.preventDefault();
    event.stopPropagation();
    const row = event.currentTarget;
    row.classList.toggle('drop-into', event.type === 'dragover');
    if (event.type === 'drop') moveEntries(draggedNodes, folder);
  }

  /**
   * Move an entry to the Trash after asking.
   * @param {Object} node the entry
   */
  async function trashEntry(node) {
    const sure = await askDialog(`Move ${node.name} to the Trash?`, {
      text: node.is_dir ? 'The folder and everything in it will move to the Trash.' : 'You can still recover it from the Trash.',
      ok: 'Move to Trash', danger: true,
    });
    if (!sure) return;
    if (failed(await call('delete_entry', node.path))) return;
    for (const tab of state.tabs.filter((item) => item.path === node.path || item.path.startsWith(`${node.path}/`))) closeTab(tab.path);
    state.selected = null;
    await loadTree();
    renderLevelSetter();
  }

  // ---------------------------------------------------------------- search

  /**
   * Draw the search panel: the box, the two switches and the last results.
   */
  function renderSearch() {
    const panel = $('search-panel');
    if (panel.dataset.ready) {
      $('search-input').focus();
      return;
    }
    panel.dataset.ready = '1';

    // the box, with case and expression switches like in an editor
    const input = h('input', { id: 'search-input', class: 'field-input', type: 'search', placeholder: 'Search in files', 'aria-label': 'Search in files' });
    const toggle = (label, title, key) => {
      const button = h('button', { class: 'search-opt', type: 'button', text: label, title, 'aria-pressed': 'false' });
      button.addEventListener('click', () => {
        state.searchOptions[key] = !state.searchOptions[key];
        button.setAttribute('aria-pressed', String(state.searchOptions[key]));
        runSearch();
      });
      return button;
    };
    panel.append(
      h('div', { class: 'search-box' }, [input, toggle('Aa', 'Match case', 'case'), toggle('.*', 'Use a regular expression', 'regex')]),
      h('div', { id: 'search-summary', class: 'hint', role: 'status' }),
      h('div', { id: 'search-results' }),
    );
    let timer = null;
    input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(runSearch, 250); });
    input.addEventListener('keydown', (event) => { if (event.key === 'Enter') { clearTimeout(timer); runSearch(); } });
    input.focus();
  }

  /**
   * Run the search and draw the results, grouped by file.
   */
  async function runSearch() {
    const query = $('search-input').value;
    const box = $('search-results');
    const summary = $('search-summary');
    clear(box);
    if (!query.trim()) { summary.textContent = ''; return; }
    const result = await call('search', query, state.searchOptions.case, state.searchOptions.regex);
    if (result.error) { summary.textContent = result.error; return; }
    summary.textContent = result.files.length
      ? `${result.total} results in ${result.files.length} files${result.truncated ? ' (first results only)' : ''}`
      : 'No results.';

    // a file header, then its matching lines
    for (const file of result.files) {
      const slash = file.path.lastIndexOf('/');
      const open = (line) => openTab(file.path).then(() => { const owner = groupOf(file.path); if (line && owner) owner.editor.goToLine(line); });
      box.append(pressable(h('div', { class: 'search-file', title: file.path, on: { click: () => open(0) } }, [
        h('span', { class: 'git-name', text: file.path.slice(slash + 1) }),
        h('span', { class: 'git-dir', text: slash > 0 ? file.path.slice(0, slash) : '' }),
        h('span', { class: `badge lv${file.level}`, text: String(file.level) }),
      ])));
      for (const match of file.matches) {
        box.append(pressable(h('div', { class: 'search-line', on: { click: () => open(match.line) } }, [
          h('span', { class: 'search-no', text: String(match.line) }), h('span', { class: 'search-text', text: match.text }),
        ])));
      }
    }
  }

  // ---------------------------------------------------------------- what the model sees

  // ---------------------------------------------------------------- git

  // the views of the left panel: its title, its button in the strip, and the elements it shows
  const SIDEBARS = {
    files: { title: 'Project', button: 'btn-explorer', shows: ['tree', 'level-setter'] },
    search: { title: 'Search', button: 'btn-search', shows: ['search-panel'] },
    git: { title: 'Source control', button: 'btn-git', shows: ['git-panel'] },
    chats: { title: 'Saved chats', button: 'btn-chats', shows: ['chats-panel'] },
  };

  /**
   * Show one view in the left panel: the files, the search, the source control or the saved chats.
   * @param {string} view a key of `SIDEBARS`
   */
  function setSidebar(view) {
    state.sidebar = view;
    for (const [name, entry] of Object.entries(SIDEBARS)) {
      for (const id of entry.shows) $(id).hidden = name !== view;
      $(entry.button).setAttribute('aria-pressed', String(name === view));
    }
    $('explorer-title').textContent = SIDEBARS[view].title;
    if (view === 'git') refreshGit();
    if (view === 'search') renderSearch();
    if (view === 'chats') refreshChats();
  }

  /**
   * Switch a view on, or go back to the files when it is already shown.
   * @param {string} view the view
   */
  function toggleSidebar(view) {
    setSidebar(state.sidebar === view ? 'files' : view);
  }

  // grows when an action on the repository starts and ends, so a status asked in between is known to be old
  let gitActions = 0;
  // what the source control panel shows, so that a status that changes nothing does not redraw it
  let gitDrawn = '';

  /**
   * Ask for the repository status and redraw the status bar, the badge and the panel.
   */
  async function refreshGit() {
    if (state.closing) return;
    const actions = gitActions;
    const status = await call('git_status');
    if (status.error || actions !== gitActions) return;
    state.git = status;
    const count = status.repo ? status.staged.length + status.changes.length : 0;

    // the status bar: branch, distance from the remote, and a dot when there are changes
    const branch = $('st-branch');
    branch.hidden = !status.repo;
    if (status.repo) {
      clear(branch);
      branch.append(icon('branch', 14), h('span', { text: status.branch }));
      if (count) branch.append(h('span', { class: 'st-dirty', title: `${count} changed files` }, [icon('dot', 8)]));
      if (status.ahead || status.behind) branch.append(h('span', { text: `↑${status.ahead} ↓${status.behind}` }));
    }
    const badge = $('git-badge');
    badge.hidden = !count;
    badge.textContent = count > 99 ? '99+' : String(count);
    // a redraw replaces every button, and a click that falls on it is lost
    if (state.sidebar === 'git' && JSON.stringify([status, state.gitNote]) !== gitDrawn) renderGit(status);
  }

  /**
   * Show what other programs did in the folder: new, moved or deleted files, and the status of the repository.
   */
  function refreshDisk() {
    if (state.closing) return;
    loadTree(true);
    refreshGit();
  }

  /**
   * Run a Git call and show its failure in the panel, where the user is looking.
   * @param {string} name the API method
   * @param {...*} args its arguments
   * @returns {Promise<Object|null>} the new status, or null when it failed
   */
  async function gitCall(name, ...args) {
    gitActions += 1;
    const result = await call(name, ...args);
    gitActions += 1;
    state.gitNote = result && result.error ? result.error : '';
    if (state.gitNote) {
      if (state.git) renderGit(state.git);
      return null;
    }
    state.git = result;
    renderGit(result);
    refreshGit();
    return result;
  }

  /**
   * Show the changes of a file in a window, with added and removed lines colored.
   * @param {Object} item the changed file
   * @param {boolean} staged whether the staged changes are wanted
   */
  async function showDiff(item, staged) {
    const result = await call('git_diff', item.path, staged, item.state === '?');
    if (result.error) { state.gitNote = result.error; renderGit(state.git); return; }
    const lines = result.text.split('\n').map((line) => {
      let kind = '';
      if (line.startsWith('+') && !line.startsWith('+++')) kind = 'add';
      else if (line.startsWith('-') && !line.startsWith('---')) kind = 'del';
      else if (line.startsWith('@@')) kind = 'hunk';
      return h('div', { class: `diff-line ${kind}`, text: line || ' ' });
    });
    // the lines scroll in a wide sheet; its body takes the keyboard, so the arrows scroll it
    const body = h('div', { class: 'diff-body', tabindex: '0', 'aria-label': `Changes in ${item.path}` }, lines);
    openSheet({ title: `${item.path}${staged ? ' (staged)' : ''}`, className: 'diff-sheet', body: [body] });
    body.focus();
  }

  /**
   * One changed file in the source control list.
   * @param {Object} item `path`, `state` and `level`
   * @param {boolean} staged whether it is in the staged list
   * @returns {HTMLElement} the row
   */
  function gitRow(item, staged) {
    const slash = item.path.lastIndexOf('/');
    const name = item.path.slice(slash + 1);
    const folder = slash > 0 ? item.path.slice(0, slash) : '';
    const locked = item.locked && !staged;
    const button = (name, label, handler, disabled) => h('button', {
      class: 'git-act', type: 'button', disabled: disabled ? 'disabled' : undefined, 'aria-label': `${label} ${item.path}`, title: label,
      on: { click: (event) => { event.stopPropagation(); handler(); } },
    }, [icon(name, 14)]);
    const action = button(staged ? 'minus' : 'plus', locked ? 'Credentials files are never staged' : staged ? 'Unstage' : 'Stage',
      () => (staged ? gitCall('git_unstage', [item.path]) : stageFile(item)), locked);
    const buttons = [];
    if (item.state !== 'D') buttons.push(button('open', 'Open file', () => openTab(item.path), false));
    if (!staged) buttons.push(button('undo', item.state === '?' ? 'Move to Trash' : 'Discard changes', () => discardChange(item), false));
    buttons.push(action);
    const row = h('div', { class: `git-row${item.state === 'D' ? ' deleted' : ''}`, role: 'listitem', title: `${item.path} · ${STATE_WORDS[item.state] || item.state}` }, [
      h('span', { class: 'git-name', text: name }),
      h('span', { class: 'git-dir', text: folder }),
      locked ? h('span', { class: 'git-lock', 'aria-hidden': 'true' }, [icon('lock', 12)]) : '',
      ...buttons,
      h('span', { class: `git-state s${item.state === '?' ? 'u' : item.state}`, text: item.state === '?' ? 'U' : item.state }),
    ].filter(Boolean));
    row.addEventListener('click', () => showDiff(item, staged));
    pressable(row);
    return row;
  }

  /**
   * Stage a file, asking first when it is hidden from the model: a commit can leave this computer with a push.
   * @param {Object} item the changed file
   */
  async function stageFile(item) {
    const hidden = item.level === 1;
    if (hidden && !await askDialog(`Stage ${item.path}?`, {
      text: 'You hid this file from the model. Once committed, a push sends it to the remote repository.', ok: 'Stage',
    })) return;
    await gitCall('git_stage', [item.path], hidden);
  }

  /**
   * Ask, then throw away the changes of a file.
   * @param {Object} item the changed file
   */
  async function discardChange(item) {
    const isNew = item.state === '?';
    const sure = await askDialog(isNew ? `Move ${item.path} to the Trash?` : `Discard the changes in ${item.path}?`, {
      text: isNew ? 'The file is not tracked by Git yet.' : 'The file goes back to the last commit. This cannot be undone.',
      ok: isNew ? 'Move to Trash' : 'Discard', danger: true,
    });
    if (sure) await gitCall('git_discard', item.path);
  }

  /**
   * Draw the source control panel.
   * @param {Object} status the answer of `git_status`
   */
  function renderGit(status) {
    gitDrawn = JSON.stringify([status, state.gitNote]);
    const panel = $('git-panel');
    clear(panel);

    // no git, or no repository yet
    if (!status.available) {
      panel.append(h('div', { class: 'empty-note' }, [h('p', { text: 'Git is not installed on this computer.' })]));
      return;
    }
    // a repository that names its own programs is not touched until the user trusts it
    if (status.untrusted) {
      panel.append(h('div', { class: 'empty-note' }, [
        h('p', { text: 'This repository can run its own programs on this computer, outside the sandbox. Git is off until you trust it.' }),
        h('p', { text: `It sets: ${status.untrusted.join(', ')}.` }),
        h('button', { class: 'primary-btn', type: 'button', text: 'Trust this repository', on: { click: () => gitCall('git_trust') } }),
      ]));
      return;
    }
    if (!status.repo) {
      panel.append(h('div', { class: 'empty-note' }, [
        h('p', { text: 'This folder is not a Git repository.' }),
        h('button', { class: 'primary-btn', type: 'button', text: 'Initialize Repository', on: { click: () => gitCall('git_init') } }),
      ]));
      return;
    }

    // the message box and the commit button; the keyboard shortcut is the one of editors
    const message = h('textarea', { id: 'git-message', class: 'field-input', placeholder: 'Message (⌘Enter to commit)', 'aria-label': 'Commit message', rows: '2' });
    message.value = state.gitMessage || '';
    message.addEventListener('input', () => { state.gitMessage = message.value; });
    const commit = h('button', { class: 'primary-btn git-commit', type: 'button', text: 'Commit', disabled: status.staged.length ? undefined : 'disabled' });
    const doCommit = async () => {
      if (await gitCall('git_commit', message.value)) state.gitMessage = '';
    };
    commit.addEventListener('click', doCommit);
    message.addEventListener('keydown', (event) => { if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) doCommit(); });
    // pull, push and fetch only make sense with a remote
    const sync = (action, label) => h('button', {
      class: 'ghost-btn git-sync', type: 'button', text: label, disabled: status.remote ? undefined : 'disabled',
      title: status.remote ? label : 'This repository has no remote', on: { click: async (event) => {
        const target = event.currentTarget;
        target.textContent = `${label}…`;
        target.disabled = true;
        await gitCall('git_sync', action);
      } },
    });
    if (state.gitNote) panel.append(h('div', { class: 'error-note', role: 'alert', text: state.gitNote }));
    panel.append(
      h('div', { class: 'git-sync-row' }, [sync('pull', 'Pull'), sync('push', 'Push'), sync('fetch', 'Fetch')]),
      h('div', { class: 'git-commit-box' }, [message, commit]),
    );

    // the two lists, each with a button for all of its files
    const section = (title, items, staged) => {
      if (!items.length) return;
      const all = h('button', {
        class: 'git-act', type: 'button', 'aria-label': staged ? 'Unstage all' : 'Stage all', title: staged ? 'Unstage all' : 'Stage all',
        on: { click: () => gitCall(staged ? 'git_unstage' : 'git_stage') },
      }, [icon(staged ? 'minus' : 'plus', 14)]);
      panel.append(
        h('div', { class: 'git-head' }, [h('span', { text: `${title}` }), h('span', { class: 'git-count', text: String(items.length) }), all]),
        h('div', { role: 'list', class: 'git-list' }, items.map((item) => gitRow(item, staged))),
      );
    };
    section('Staged Changes', status.staged, true);
    section('Changes', status.changes, false);
    if (!status.staged.length && !status.changes.length) panel.append(h('div', { class: 'empty-note' }, [h('p', { text: 'No changes.' })]));
  }

  /**
   * Open the branch list over the status bar: switch to a branch, create one, merge one or delete one.
   * @param {string} mode `switch`, `merge` or `delete`
   */
  async function branchMenu(mode = 'switch') {
    closeMenu();
    const result = await call('git_branches');
    if (failed(result)) return;

    // after an action the files may have changed on disk: reload the tree
    const run = async (method, ...args) => {
      closeMenu();
      if (await gitCall(method, ...args)) await loadTree();
    };
    const others = result.branches.filter((name) => name !== result.current);
    const items = [];
    if (mode === 'switch') {
      for (const name of result.branches) {
        items.push(h('button', { class: `ctx-item${name === result.current ? ' active' : ''}`, role: 'menuitem',
          on: { click: () => run('git_checkout', name, false) } }, [name]));
      }
      items.push(h('div', { class: 'ctx-sep', role: 'separator' }));
      items.push(h('button', { class: 'ctx-item', role: 'menuitem', on: { click: async () => {
        closeMenu();
        const name = await askDialog('New branch', { value: '', ok: 'Create' });
        if (name) run('git_checkout', name, true);
      } } }, ['Create new branch…']));
      if (others.length) {
        items.push(h('button', { class: 'ctx-item', role: 'menuitem', on: { click: () => branchMenu('merge') } }, ['Merge a branch into this one…']));
        items.push(h('button', { class: 'ctx-item', role: 'menuitem', on: { click: () => branchMenu('delete') } }, ['Delete a branch…']));
      }
    } else {
      items.push(h('div', { class: 'ctx-title', text: mode === 'merge' ? `Merge into ${result.current}` : 'Delete branch' }));
      for (const name of others) {
        items.push(h('button', { class: 'ctx-item', role: 'menuitem', on: { click: async () => {
          closeMenu();
          if (mode === 'merge') { run('git_merge', name); return; }
          const sure = await askDialog(`Delete the branch ${name}?`, { text: 'Only a branch that is already merged can be deleted.', ok: 'Delete', danger: true });
          if (sure) run('git_delete_branch', name);
        } } }, [name]));
      }
    }
    // the list opens above the branch in the status bar, and Escape gives the keyboard back to it
    showFloatingMenu(items, { above: $('st-branch').getBoundingClientRect() }, { onEscape: () => $('st-branch').focus() });
  }

  /**
   * Close the context menu, if one is open.
   */
  function closeMenu() {
    closeFloatingMenu();
    for (const button of document.querySelectorAll('.menu-btn, .composer-btn')) button.setAttribute('aria-expanded', 'false');
  }

  /**
   * Open the right-click menu of a row: open or expand, copy the path, and the level of the file or folder.
   * @param {MouseEvent} event the right click
   * @param {Object} node the node of the tree
   * @param {number} depth how deep it is
   */
  function rowMenu(event, node, depth) {
    event.preventDefault();
    closeMenu();

    // select the row first, so the level setter follows the menu; a row of the marked group keeps the group
    if (!selection().includes(node)) state.marked.clear();
    else state.marked = new Set(selection().map((item) => item.path));
    state.selected = node.path;
    renderTree();
    renderLevelSetter();

    // one entry builder for plain actions and for levels
    const items = [];
    const entry = (label, action, extra = {}) => h('button', {
      class: `ctx-item${extra.class ? ` ${extra.class}` : ''}`, role: 'menuitem', ...(extra.disabled ? { disabled: 'disabled' } : {}),
      on: { click: () => { closeMenu(); action(); } },
    }, extra.children || [label]);
    const nodes = selection();
    if (nodes.length > 1) {
      items.push(entry('Copy paths', () => navigator.clipboard && navigator.clipboard.writeText(nodes.map((item) => item.path).join('\n'))));
      items.push(entry('Move to…', () => moveDialog(nodes)));
      items.push(h('div', { class: 'ctx-sep', role: 'separator' }));
    } else {
      items.push(entry(node.is_dir ? 'Expand or collapse' : 'Open', () => pickNode(node, depth)));
      if (!node.is_dir) items.push(entry('Open with default app', () => openOutside(node.path, false)));
      items.push(entry('Show in Finder', () => openOutside(node.path, true)));
      items.push(entry('Copy path', () => navigator.clipboard && navigator.clipboard.writeText(node.path)));
      items.push(h('div', { class: 'ctx-sep', role: 'separator' }));
      items.push(entry('New file…', () => createEntry(node, false)));
      items.push(entry('New folder…', () => createEntry(node, true)));
      items.push(entry('Rename…', () => renameEntry(node)));
      items.push(entry('Move to…', () => moveDialog([node])));
      items.push(entry('Move to Trash…', () => trashEntry(node)));
      items.push(h('div', { class: 'ctx-sep', role: 'separator' }));

    }

    // a script has a second setting: the level says what the model sees, this one whether it is a tool of the model
    if (nodes.every((item) => item.tool)) {
      items.push(h('div', { class: 'ctx-title', text: 'Tool of the model' }));
      for (const [mode, { label }] of Object.entries(TOOL_MODES)) {
        items.push(entry(label, () => chooseTool(nodes, mode), { class: sharedTool(nodes) === mode ? 'active' : '', disabled: nodes.every((item) => item.level === 1) && mode !== 'no' }));
      }
      items.push(entry('How tools work…', () => openSettings('tools')));
      items.push(h('div', { class: 'ctx-sep', role: 'separator' }));
    }
    let title = node.is_dir ? 'Level for files in this folder' : 'Level: what the model sees';
    if (nodes.length > 1) title = `Level of the ${nodes.length} selected`;
    items.push(h('div', { class: 'ctx-title', text: title }));

    // the same choices as the level setter, with the current one marked
    const current = sharedRule(nodes);
    for (const value of [1, 2, 3, 4, 'auto']) {
      const active = value === 'auto' ? current === null : value === current;
      items.push(entry('', () => chooseLevel(nodes, value), {
        class: `${value === 'auto' ? '' : `lv${value}`}${active ? ' active' : ''}`, disabled: nodes.every((item) => item.locked),
        children: value === 'auto' ? [nodes.every((item) => item.is_dir) ? 'No rule' : 'Automatic'] : [
          h('span', { class: 'num', text: String(value) }), h('span', { text: levelName(value) }),
        ],
      }));
    }

    // place it at the pointer, kept inside the window; Escape closes it and returns to the tree
    showFloatingMenu(items, { x: event.clientX, y: event.clientY }, { onEscape: () => $('tree').focus() });
  }

  /**
   * Open a file with its app, or show it in the Finder. A file that could run a program is only shown.
   * @param {string} path the file or folder
   * @param {boolean} reveal true for the Finder
   */
  async function openOutside(path, reveal) {
    const result = await call('open_outside', path, reveal);
    if (!failed(result) && result.revealed && !reveal) showNotice('This kind of file is only shown in the Finder: opening it could run a program.');
  }

  /**
   * Select a node: a folder is expanded or collapsed, a file is opened in a tab.
   * @param {Object} node the node of the tree
   * @param {number} depth how deep it is
   * @param {boolean} [preview] true to show a file in the preview tab
   */
  async function pickNode(node, depth, preview = false) {
    // select it first, so the level setter follows; the tree keeps the keyboard focus
    state.marked.clear();
    state.selected = node.path;
    $('tree').focus();
    if (node.is_dir) state.expanded.set(node.path, !isExpanded(node, depth));
    else await openTab(node.path, preview);
    renderTree();
    renderLevelSetter();
  }

  /**
   * Move around the tree with the keyboard, like an editor explorer.
   * @param {KeyboardEvent} event the key press on the tree
   */
  function treeKey(event) {
    // find the selected row among the visible ones
    const rows = state.visible;
    const index = rows.findIndex((item) => item.node.path === state.selected);
    const current = rows[index];
    const select = (item) => {
      // Shift extends the marked rows, any other move drops them
      if (event.shiftKey) { markRange(item.node); return; }
      state.marked.clear();
      state.selected = item.node.path;
      renderTree();
      renderLevelSetter();
    };
    if (event.key === 'Escape' && state.marked.size) { mark([], state.selected); return; }
    const keys = ['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Enter'];
    if (!keys.includes(event.key) || !rows.length) return;
    event.preventDefault();

    // up and down move, with nothing selected they start at the ends
    if (event.key === 'ArrowDown') select(rows[Math.min(rows.length - 1, index + 1)]);
    else if (event.key === 'ArrowUp') select(rows[Math.max(0, index - 1)]);
    else if (!current) select(rows[0]);

    // right opens a folder, then enters it; left closes it, then goes to its parent
    else if (event.key === 'ArrowRight' && current.node.is_dir) {
      if (!isExpanded(current.node, current.depth)) {
        state.expanded.set(current.node.path, true);
        renderTree();
      } else if (rows[index + 1] && rows[index + 1].parent === current.node) select(rows[index + 1]);
    } else if (event.key === 'ArrowLeft') {
      if (current.node.is_dir && isExpanded(current.node, current.depth)) {
        state.expanded.set(current.node.path, false);
        renderTree();
      } else if (current.parent) select(rows.find((item) => item.node === current.parent));
    } else if (event.key === 'Enter') pickNode(current.node, current.depth);
  }

  /**
   * Draw the level setter under the tree: counts per level, the selected path and the level buttons.
   */
  function renderLevelSetter() {
    // count the files, not the folders, per level
    const counts = { 1: 0, 2: 0, 3: 0, 4: 0 };
    for (const node of state.nodes.values()) if (!node.is_dir) counts[node.level] += 1;
    state.levelCounts = counts;
    for (const strip of document.querySelectorAll('.level-counts')) drawLevelCounts(strip);

    // describe the selection; with nothing selected the card keeps its shape, with every choice disabled
    const nodes = selection();
    const many = nodes.length > 1;
    const node = nodes.length ? state.nodes.get(state.selected) || nodes[0] : undefined;
    const isTool = !many && node?.tool && node.tool !== 'no' && node.level !== 1;
    $('level-now').textContent = node && !many ? `${levelLabel(node.level)}${isTool ? (node.tool === 'internet' ? ' · tool · web' : ' · tool') : ''}` : '';
    let name = 'Nothing selected';
    let source = 'Select a file or folder';
    if (many) [name, source] = [`${nodes.length} selected`, 'One choice applies to all'];
    else if (node) [name, source] = [node.is_dir ? `${node.name}/` : node.name, selectionSource(node)];
    for (const [id, text, tip] of [['sel-name', name, node && !many ? node.path : name], ['sel-source', source, source]]) {
      $(id).textContent = text;
      $(id).dataset.tip = tip;
    }

    // one row per level; the one in force is pressed, and Reset removes the choice of the user
    const rules = nodes.map((item) => (item.is_dir ? item.rule_level : item.level));
    const current = rules.every((value) => value === rules[0]) ? rules[0] : null;
    const locked = nodes.every((item) => item.locked);
    $('level-reset').disabled = locked || sharedRule(nodes) === null;
    $('level-reset').onclick = () => chooseLevel(nodes, 'auto');
    $('level-opts').replaceChildren(...[1, 2, 3, 4].map((value) => h('button', {
      class: `lv${value}`, type: 'button', 'aria-pressed': String(value === current), 'aria-label': `Level ${levelLabel(value)}`,
      title: `Level ${value} · ${levelName(value)}\nThe model: ${LEVEL_TEXTS[value]}`,
      on: { click: () => chooseLevel(nodes, value) }, ...(locked ? { disabled: 'disabled' } : {}),
    }, [h('span', { class: 'num', text: String(value) }), h('span', { text: levelName(value) })])));
    renderToolSetter(nodes);
  }

  /**
   * The level chosen by the user that these entries share: a folder rule or a file set by hand.
   * @param {Object[]} nodes the entries
   * @returns {number|null|undefined} the level, null when none has a choice, undefined when they differ
   */
  function sharedRule(nodes) {
    const rules = new Set(nodes.map((node) => (node.is_dir ? node.rule_level : node.source === 'manual' ? node.level : null) ?? null));
    return rules.size === 1 ? [...rules][0] : undefined;
  }

  /**
   * The tool mode these scripts share.
   * @param {Object[]} nodes the scripts
   * @returns {string|undefined} `no`, `sandbox` or `internet`; undefined when they differ
   */
  function sharedTool(nodes) {
    return nodes.every((node) => node.tool === nodes[0].tool) ? nodes[0].tool : undefined;
  }

  /**
   * Draw the second setting of the selection: whether it is a tool of the model. Only scripts can be one; for anything
   * else the choices are disabled and the line below says why.
   * @param {Object[]} nodes the selected entries
   */
  function renderToolSetter(nodes) {
    // a level 1 script can only stop being a tool
    const scripts = nodes.length > 0 && nodes.every((node) => node.tool);
    const hidden = scripts && nodes.every((node) => node.level === 1);
    const current = scripts ? sharedTool(nodes) : undefined;
    $('tool-opts').replaceChildren(...Object.entries(TOOL_MODES).map(([mode, { short, label, meaning }]) => h('button', {
      type: 'button', 'aria-pressed': String(current === mode), 'aria-label': label, title: `${label}\n${meaning}`, text: short,
      on: { click: () => chooseTool(nodes, mode) }, ...(!scripts || (hidden && mode !== 'no') ? { disabled: 'disabled' } : {}),
    })));

    // one line about the choice in force
    let note = current ? TOOL_MODES[current].note : 'Different settings';
    if (!scripts) note = 'Only scripts can be tools';
    else if (hidden) note = 'Not offered while hidden';
    $('tool-note').textContent = note;
    $('tool-note').dataset.tip = note;
  }

  /**
   * Draw the files per level in the bar of a chat, as chips in the color of each level.
   * @param {HTMLElement} strip the `.level-counts` box of a chat bar
   */
  function drawLevelCounts(strip) {
    // nothing to draw before the tree is read
    const counts = state.levelCounts;
    clear(strip);
    if (!counts) return;
    for (const level of [1, 2, 3, 4]) strip.append(h('span', {
      class: `lv${level}`, title: `${levelLabel(level)}: ${counts[level]} files. ${(LEVELS[level] || {}).meaning || ''}`,
    }, [
      h('b', { text: String(level) }), h('span', { text: levelName(level) }), h('i', { text: String(counts[level]) }),
    ]));
  }

  /**
   * Say where the level of the selection comes from, or what rule a folder has.
   * @param {Object} node the selected node
   * @returns {string} a short description
   */
  function selectionSource(node) {
    // folders have no level of their own, only an optional rule for their files
    if (node.locked) return node.is_dir ? 'Locked: secrets folder' : 'Locked: credentials file';
    if (node.is_dir) {
      return node.has_rule ? 'Folder rule for its files' : 'Folder without a rule';
    }
    return node.source === 'manual' ? 'Set by you' : `Automatic · ${SOURCE_LABELS[node.source] || node.source}`;
  }

  /**
   * Make a script a tool of the model, or an ordinary file again.
   * @param {Object|Object[]} entries the script, or several
   * @param {string} mode `no`, `sandbox` or `internet`
   */
  async function chooseTool(entries, mode) {
    // a hidden script cannot become a tool, and one already in this mode needs nothing
    const nodes = [entries].flat().filter((node) => node.tool !== mode && (mode === 'no' || node.level !== 1));
    if (!nodes.length) return;
    const name = nodes.length === 1 ? nodes[0].name : `${nodes.length} scripts`;

    // the internet is the one choice that takes a script out of the sandbox, so it is explained first
    if (mode === 'internet' && !(await askDialog(`Give ${name} the internet?`, {
      text: 'The model gets each one as a tool that runs outside the sandbox, with your rights and the real values, and chooses its arguments. '
        + 'You are asked before each command. Its whole folder is protected: the model can read the scripts in it but not change them.'
        + (nodes.length > 1 ? `\n${nodes.map((node) => node.path).join('\n')}` : ''),
      ok: nodes.length === 1 ? 'Make it a tool' : 'Make them tools',
    }))) return;

    // one script at a time; what was already changed is shown also when a later one is refused
    let added = 0;
    for (const node of nodes) {
      const result = await call('set_tool', node.path, mode);
      if (failed(result)) break;
      added += result.protected.length;
    }
    await loadTree();
    // the protection is written in the rules, which may be open in a tab
    if (added && state.tabs.some((tab) => tab.path === '.ombria.toml')) await reloadCleanTabs();
    // the protection stays when the internet is taken away, so it is said: otherwise the model just cannot edit
    const lost = nodes.filter((node) => node.tool === 'internet');
    if (lost.length) {
      showNotice(`${lost.length === 1 ? `${lost[0].name} has` : `${lost.length} scripts have`} no internet any more. The folder is still protected: the model can read it but not change it.`, {
        label: 'Open the rules', run: () => { closeSettings(); openTab('.ombria.toml'); },
      });
    }
  }

  /**
   * Set the level of one or more files or folders.
   * @param {Object|Object[]} entries the entry of the tree, or several
   * @param {number|string} value the level, or `auto`
   */
  async function chooseLevel(entries, value) {
    // Python writes the rules in the project file; a locked entry cannot change
    const paths = [entries].flat().filter((node) => !node.locked).map((node) => node.path);
    if (!paths.length || failed(await call('set_level', paths, value))) return;
    await loadTree();
    // the rules may be open in a tab: an old text saved later would undo this choice
    if (state.tabs.some((tab) => tab.path === '.ombria.toml')) await reloadCleanTabs();
    await refreshAllViews();
    await refreshSent();
  }

  // ---------------------------------------------------------------- editor

  // ---------------------------------------------------------------- workbench: the tree of groups

  // The workbench is a tree. A group holds tabs and shows the active one. A split puts its children side by side
  // (`row`) or one above the other (`column`), each with its share of the space in `sizes`. A tab is a file, keyed
  // `file:<path>`, or a view, keyed by its id. A tab is in one group at a time, so it is never shown twice.
  const FILE_KEY = 'file:';
  const TAB_DRAG_TYPE = 'application/x-ombria-tab';
  // the rows of the tree travel under their own type, so no editor or group takes them
  const TREE_DRAG_TYPE = 'application/x-ombria-entry';
  let draggedNodes = [];
  const DROP_ZONES = ['left', 'right', 'top', 'bottom', 'center'];
  const SAVED_VIEWS = ['chat', 'terminal', 'runs'];
  const WORKBENCH_KEY = 'ombria.workbench';
  const MIN_SHARE = 0.08;
  const LEVEL_TEXTS = {
    1: 'the model can never read it, and its content is never sent.',
    2: 'the model sees only fields, types and counts, never the values.',
    3: 'the names, IBANs and secrets found are masked before sending.',
    4: 'sent as is; the secrets found are still masked.',
  };

  // the second setting of a script, in the words used by the tree, the card under it, the menu and the settings
  const TOOL_MODES = {
    no: { short: 'Off', label: 'Not a tool', note: 'Cannot be called by name', meaning: 'The model cannot call it. It can only run it as code, in the sandbox, without internet.' },
    sandbox: {
      short: 'Sandbox', label: 'Tool, in the sandbox', note: 'Callable, without internet',
      meaning: 'The model can call it by name. It runs in the sandbox, without internet.',
    },
    internet: {
      short: 'Internet', label: 'Tool, with internet', note: 'Callable, asks you first',
      meaning: 'The model can call it by name. It runs outside the sandbox, with internet and your rights: you are asked before each command.',
    },
  };

  // the tab being dragged, a key of the tree, or null
  let draggedTab = null;
  // the id of the group with the keyboard; a new file or view opens in it
  let focusedId = '';
  // the group that fills the workbench, or an empty text
  let maximizedId = '';
  // the element of each group, by id: a group keeps its editor while it moves in the tree
  const frames = new Map();
  // the shape of the tree when it was last drawn; the tree is drawn again only when its shape changes
  let shownShape = '';
  let groupCount = 0;

  // the tree in use; it is read once, when the script starts
  let root = loadWorkbench();

  /**
   * A new id for a group, unique in this window and in the saved layout.
   * @returns {string} the id
   */
  function newId() {
    // the time keeps the ids of two sessions apart, the counter keeps them apart in one
    groupCount += 1;
    return `group-${Date.now().toString(36)}-${groupCount.toString(36)}`;
  }

  /**
   * A group with the given tabs; its first tab is the one shown.
   * @param {Array<string>} tabs the keys of the tabs
   * @returns {Object} the group node
   */
  function newGroup(tabs = []) {
    return { type: 'group', id: newId(), tabs, active: tabs[0] || '' };
  }

  /**
   * The share of the height that the terminal panel takes when it is created: less in a short window.
   * @returns {number} a fraction of the height
   */
  function terminalShare() {
    // a saved layout keeps its sizes; this only decides the first ones
    return window.innerHeight < SHORT_WINDOW_PIXELS ? 0.2 : 0.28;
  }

  /**
   * The layout when nothing is saved: one area for the files and the chat. The terminal opens below it when it is asked.
   * @param {Array<string>} files the files to put in the editor, so resetting the layout keeps them open
   * @returns {Object} the tree
   */
  function defaultWorkbench(files = []) {
    // files and the chat are tabs of one area, with the whole height for them
    return newGroup([...files, 'chat']);
  }

  /**
   * Read a saved node, keeping only what is valid: unknown views and repeated tabs are dropped.
   * @param {*} value the saved node
   * @returns {Object|null} the node, or null when it is not valid
   */
  function readNode(value) {
    // a group keeps the saved views it names; a split keeps the children that are valid, with their sizes
    if (!value || typeof value !== 'object') return null;
    if (value.type === 'group') {
      const tabs = Array.isArray(value.tabs) ? [...new Set(value.tabs.filter((key) => SAVED_VIEWS.includes(key)))] : [];
      return {
        type: 'group',
        id: String(value.id || newId()),
        tabs,
        active: tabs.includes(value.active) ? value.active : (tabs[0] || ''),
      };
    }
    if (value.type !== 'split' || !['row', 'column'].includes(value.axis) || !Array.isArray(value.children)) return null;
    const parts = value.children
      .map((child, index) => ({ node: readNode(child), size: Number(value.sizes?.[index]) }))
      .filter((part) => part.node);
    if (!parts.length) return null;
    if (parts.length === 1) return parts[0].node;
    const sizes = parts.map((part) => (Number.isFinite(part.size) && part.size > 0 ? part.size : 1));
    const total = sizes.reduce((sum, size) => sum + size, 0);
    return {
      type: 'split',
      axis: value.axis,
      sizes: sizes.map((size) => size / total),
      children: parts.map((part) => part.node),
    };
  }

  /**
   * Keep each tab in one group only: a tab that an earlier group already holds is dropped from the later one.
   * @param {Object} node the tree, changed in place
   * @param {Set<string>} seen the tabs already placed
   */
  function unclaim(node, seen) {
    // the walk goes left to right and top to bottom, as the groups are drawn
    if (node.type === 'group') {
      node.tabs = node.tabs.filter((key) => !seen.has(key));
      for (const key of node.tabs) seen.add(key);
      if (!node.tabs.includes(node.active)) node.active = node.tabs[0] || '';
      return;
    }
    for (const child of node.children) unclaim(child, seen);
  }

  /**
   * Read the saved layout. A broken or old value gives the default layout.
   * @returns {Object} the tree, always valid
   */
  function loadWorkbench() {
    // the saved views only: files are open again only when the user opens them
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(WORKBENCH_KEY) || 'null'); } catch (error) { saved = null; }
    const tree = readNode(saved);
    if (!tree) return defaultWorkbench();
    unclaim(tree, new Set());
    return tree;
  }

  /**
   * Save the tree without its files, so the next start opens the same arrangement.
   */
  function saveWorkbench() {
    // a missing or full storage is not worth an error
    try { localStorage.setItem(WORKBENCH_KEY, JSON.stringify(plainNode(root))); } catch (error) { /* keep the layout in memory */ }
  }

  /**
   * A copy of a node with only what is saved: the views, not the files.
   * @param {Object} node the node
   * @returns {Object} the copy
   */
  function plainNode(node) {
    if (node.type === 'group') {
      const tabs = node.tabs.filter((key) => SAVED_VIEWS.includes(key));
      return { type: 'group', id: node.id, tabs, active: tabs.includes(node.active) ? node.active : (tabs[0] || '') };
    }
    return { type: 'split', axis: node.axis, sizes: node.sizes, children: node.children.map(plainNode) };
  }

  /**
   * Every group of the tree, from left to right and top to bottom.
   * @param {Object} node the node to start from
   * @param {Array<Object>} list the groups found so far
   * @returns {Array<Object>} the groups
   */
  function groups(node = root, list = []) {
    if (node.type === 'group') list.push(node);
    else for (const child of node.children) groups(child, list);
    return list;
  }

  /**
   * Find a group by its id.
   * @param {string} id the id
   * @returns {Object|undefined} the group
   */
  function findGroup(id) {
    return groups().find((group) => group.id === id);
  }

  /**
   * Find the group that holds a tab.
   * @param {string} key the tab
   * @returns {Object|undefined} the group, or undefined when the tab is not on the page
   */
  function groupOf(key) {
    return groups().find((group) => group.tabs.includes(key));
  }

  /**
   * Whether a tab is on the page.
   * @param {string} key the tab
   * @returns {boolean} true when a group holds it
   */
  function hasKey(key) {
    return Boolean(groupOf(key));
  }

  /**
   * Find the split that holds a node, and where it sits in it.
   * @param {Object} target the node
   * @param {Object} node the node to search from
   * @returns {{parent: Object, index: number}|null} the split and the index, or null for the root
   */
  function parentOf(target, node = root) {
    if (node.type !== 'split') return null;
    const index = node.children.indexOf(target);
    if (index >= 0) return { parent: node, index };
    for (const child of node.children) {
      const found = parentOf(target, child);
      if (found) return found;
    }
    return null;
  }

  /**
   * Put a node in the place of another one; the root is replaced when the node is the root.
   * @param {Object} old the node to replace
   * @param {Object} next the node that takes its place
   */
  function replaceNode(old, next) {
    const holder = parentOf(old);
    if (holder) holder.parent.children[holder.index] = next;
    else root = next;
  }

  /**
   * The group that has the keyboard, or the first group.
   * @returns {Object} the group
   */
  function focusedNode() {
    return findGroup(focusedId) || groups()[0];
  }

  /**
   * The group a new file opens in. The group with the keyboard is used when it holds files or is empty; when it
   * holds only views (the chat, a terminal), the file goes to a group that already has files, or else to an empty one,
   * so opening a file never hides the chat.
   * @returns {Object} the group
   */
  function editorGroup() {
    const focused = focusedNode();
    const holdsFiles = (group) => group.tabs.some((key) => pathOf(key));
    if (holdsFiles(focused) || !focused.tabs.length) return focused;
    return groups().find(holdsFiles) || groups().find((group) => !group.tabs.length) || focused;
  }

  /**
   * The key of a file tab.
   * @param {string} path the file
   * @returns {string} the key
   */
  function fileKey(path) {
    return `${FILE_KEY}${path}`;
  }

  /**
   * The path of a file tab, or an empty string for a view.
   * @param {string} key the tab
   * @returns {string} the path
   */
  function pathOf(key) {
    return key.startsWith(FILE_KEY) ? key.slice(FILE_KEY.length) : '';
  }

  /**
   * Give the keyboard to a group, and mark it.
   * @param {string} id the group
   */
  function focusGroup(id) {
    focusedId = id;
    for (const group of groups()) frameOf(group).el.classList.toggle('focused', group.id === id);
  }

  /**
   * The element of a group, created from the template the first time. It has the tab strip, the file part with its
   * editor and model view, the view part where a view is shown, and the hint of an empty group.
   * @param {Object} group the group
   * @returns {Object} the frame
   */
  function frameOf(group) {
    if (frames.has(group.id)) return frames.get(group.id);
    const el = $('group-template').content.firstElementChild.cloneNode(true);
    drawIcons(el);
    const frame = {
      el,
      head: el.querySelector('.group-head'),
      strip: el.querySelector('.group-tabs'),
      lastActive: '',
      filePart: el.querySelector('.file-part'),
      viewPart: el.querySelector('.view-part'),
      empty: el.querySelector('.group-empty'),
      crumbs: el.querySelector('.crumbs'),
      btnView: el.querySelector('.btn-model'),
      btnTable: el.querySelector('.btn-table'),
      btnRun: el.querySelector('.btn-run'),
      bannerEl: el.querySelector('.banner'),
      bannerChip: el.querySelector('.banner-chip'),
      bannerText: el.querySelector('.banner-text'),
      bannerMode: el.querySelector('.banner-mode'),
      legend: el.querySelector('.view-legend'),
      editorEl: el.querySelector('.editor'),
      modelEl: el.querySelector('.model-view'),
      tableEl: el.querySelector('.table-view'),
      viewerEl: el.querySelector('.file-viewer'),
      token: 0,
    };
    frame.editor = createEditor(frame.editorEl, editorChanged);
    frame.modelView = createModelView(frame.modelEl);
    frame.tableView = createTableView(frame.tableEl, {
      edit: editTable, step: stepTable, canStep: canStepTable, refuse: (message) => failed({ error: message }),
      freezeFirstColumn: () => state.preferences.freeze_first_column,
      widths: (table) => state.widths[table] || {},
      setWidths: async (table, widths) => {
        state.widths[table] = widths;
        failed(await call('set_column_widths', table, widths));
      },
    });
    frame.viewer = createViewer(frame.viewerEl, { load: (path, page) => call('preview', path, page), open: openOutside });
    // the model's view and the table view exclude each other
    frame.btnView.addEventListener('click', () => {
      state.view = !state.view;
      // leaving the model's view goes back to the default for csv and tsv files
      state.table = !state.view && state.preferences.table_on_open;
      renderEditor();
    });
    frame.btnTable.addEventListener('click', () => {
      state.table = !state.table;
      if (state.table) state.view = false;
      renderEditor();
    });
    el.addEventListener('mousedown', () => focusGroup(group.id));
    // the buttons at the end of the tab strip, and a double click on the strip, as in VSCode
    el.querySelector('.act-max').addEventListener('click', () => toggleMaximize(group.id));
    el.querySelector('.act-split').addEventListener('click', () => {
      const own = findGroup(group.id);
      if (own && own.active) moveTab(own.active, own, { zone: 'right', before: null });
    });
    frame.head.addEventListener('dblclick', (event) => {
      if (!event.target.closest('.group-actions, .tab')) toggleMaximize(group.id);
    });
    // the wheel scrolls a long strip sideways
    frame.strip.addEventListener('wheel', (event) => {
      if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) frame.strip.scrollLeft += event.deltaY;
    }, { passive: true });
    wireGroupDrops(group, frame);
    frames.set(group.id, frame);
    return frame;
  }

  /**
   * Remove an empty group from the tree. The only group of the window stays, and so does a group that is not empty.
   * @param {Object} group the group, or null
   */
  function dropEmpty(group) {
    if (!group || group.tabs.length) return;
    const holder = parentOf(group);
    if (!holder) return;
    const { parent, index } = holder;
    parent.children.splice(index, 1);
    parent.sizes.splice(index, 1);

    // the space of the group goes to the others, and a split with one child is replaced by that child
    const total = parent.sizes.reduce((sum, size) => sum + size, 0) || 1;
    parent.sizes = parent.sizes.map((size) => size / total);
    if (parent.children.length === 1) replaceNode(parent, parent.children[0]);
    if (focusedId === group.id) focusGroup(groups()[0].id);
  }

  /**
   * Take a tab out of its group. The tab next to it becomes the one shown, when the shown one leaves.
   * @param {string} key the tab
   * @returns {Object|null} the group it left, or null when it was not on the page
   */
  function takeTab(key) {
    const group = groupOf(key);
    if (!group) return null;
    const index = group.tabs.indexOf(key);
    group.tabs.splice(index, 1);
    if (group.active === key) group.active = group.tabs[Math.min(index, group.tabs.length - 1)] || '';
    return group;
  }

  /**
   * Put a tab in a group and show it there.
   * @param {string} key the tab
   * @param {Object} group the group
   * @param {number} index the place among the tabs, or -1 for the end
   */
  function addTab(key, group, index = -1) {
    if (index >= 0) group.tabs.splice(index, 0, key);
    else group.tabs.push(key);
    group.active = key;
  }

  /**
   * Make a new group next to a group, on one of its sides. When the parent already runs in that direction, the new
   * group shares the space of the old one; otherwise the old group is replaced by a split.
   * @param {Object} target the group the tab was dropped on
   * @param {string} key the tab
   * @param {string} zone `left`, `right`, `top` or `bottom`
   * @returns {Object} the new group
   */
  function splitAt(target, key, zone) {
    const axis = zone === 'left' || zone === 'right' ? 'row' : 'column';
    const after = zone === 'right' || zone === 'bottom';
    const fresh = newGroup([key]);
    const holder = parentOf(target);
    if (holder && holder.parent.axis === axis) {
      const { parent, index } = holder;
      const at = after ? index + 1 : index;
      const half = parent.sizes[index] / 2;
      parent.sizes[index] = half;
      parent.children.splice(at, 0, fresh);
      parent.sizes.splice(at, 0, half);
    } else {
      const pair = after ? [target, fresh] : [fresh, target];
      replaceNode(target, { type: 'split', axis, sizes: [0.5, 0.5], children: pair });
    }
    return fresh;
  }

  /**
   * Move a tab to a place in a group: before a tab of its strip, into the group, or to a new group on one side.
   * @param {string} key the tab
   * @param {Object} target the group it is dropped on
   * @param {{zone: string, before: (string|null)}} place where it lands
   */
  function moveTab(key, target, place) {
    const from = groupOf(key);
    if (!from) return;
    const same = from === target;

    // a tab dropped where it already is changes nothing, and so does the only tab of a group dropped on its own edge
    if (place.zone === 'strip' && same && (place.before === key || (!place.before && from.tabs[from.tabs.length - 1] === key))) return;
    if (place.zone !== 'strip' && place.zone !== 'center' && same && from.tabs.length === 1) return;

    pinTab(key);
    takeTab(key);
    let owner = target;
    if (place.zone === 'strip') addTab(key, target, target.tabs.indexOf(place.before));
    else if (place.zone === 'center') addTab(key, target);
    else {
      owner = splitAt(target, key, place.zone);
      owner.active = key;
    }
    focusGroup(owner.id);
    dropEmpty(from);
    renderWorkbench();
  }

  /**
   * Open a file in the group with the keyboard, or show it where it is when it is open. A preview takes the place of
   * the preview that the group already has, so looking through files does not pile up tabs.
   * @param {string} path the file
   * @param {boolean} [preview] true for a tab that the next preview replaces
   */
  async function openTab(path, preview = false) {
    const key = fileKey(path);
    if (!hasKey(key)) {
      const opened = await call('open_file', path);
      if (failed(opened)) return;
      // a second click may have opened the file while this one was reading it
      if (!hasKey(key)) {
        state.tabs.push({ ...opened, saved: opened.text, preview });
        const target = editorGroup();
        const old = preview ? target.tabs.find((item) => isPreview(item)) : undefined;
        const index = old ? target.tabs.indexOf(old) : -1;
        if (old) discardTab(pathOf(old));
        addTab(key, target, index);
        focusGroup(target.id);
        renderWorkbench();
      }
    }
    // opening it for good keeps a tab that was a preview
    if (!preview) pinTab(key);
    switchTab(key);
  }

  /**
   * Tell whether a tab is the preview of a file. A file with unsaved changes is never one.
   * @param {string} key the tab
   * @returns {boolean} true when the next preview may replace it
   */
  function isPreview(key) {
    const tab = state.tabs.find((item) => item.path === pathOf(key));
    return Boolean(tab && tab.preview && tab.text === tab.saved);
  }

  /**
   * Keep a preview tab open. A view or a tab that is already kept is left as it is.
   * @param {string} key the tab
   */
  function pinTab(key) {
    const tab = state.tabs.find((item) => item.path === pathOf(key));
    if (!tab || !tab.preview) return;
    tab.preview = false;
    renderTabs();
  }

  /**
   * Show a view in the group with the keyboard, or show it where it is when it is on the page.
   * @param {string} id the view
   */
  function showView(id) {
    if (!VIEWS[id]) return;
    if (hasKey(id)) {
      switchTab(id);
      return;
    }
    addTab(id, isTerminalKey(id) ? terminalGroup() : focusedNode());
    renderWorkbench();
  }

  /**
   * Tell whether a view is a terminal.
   * @param {string} id the view
   * @returns {boolean} true for `terminal`, the panel of all the terminals
   */
  function isTerminalKey(id) {
    return id === 'terminal';
  }

  /**
   * The group where a terminal is born: the one that already holds a terminal, or else a new panel along the bottom
   * of the whole workbench, where the terminal of an IDE sits. The user can move it afterwards.
   * @returns {Object} the group
   */
  function terminalGroup() {
    const holder = groups().find((group) => group.tabs.some(isTerminalKey));
    if (holder) return holder;
    const panel = newGroup();
    if (root.type === 'split' && root.axis === 'column') {
      root.sizes = [...root.sizes.map((size) => size * (1 - terminalShare())), terminalShare()];
      root.children.push(panel);
    } else {
      root = { type: 'split', axis: 'column', sizes: [1 - terminalShare(), terminalShare()], children: [root, panel] };
    }
    return panel;
  }

  /**
   * Take a view off the page. It keeps its state, and comes back from the View menu or the strip.
   * @param {string} id the view
   */
  function hideView(id) {
    dropEmpty(takeTab(id));
    renderWorkbench();
  }

  /**
   * Show a view that is off the page, or take it off when it is on the page.
   * @param {string} id the view
   */
  function toggleView(id) {
    if (hasKey(id)) hideView(id);
    else showView(id);
  }

  /**
   * Close a view from its tab. A view with its own close (a chat) runs it; the other views are only taken off the page.
   * @param {string} id the view
   */
  function closeView(id) {
    if (VIEWS[id]?.onClose) VIEWS[id].onClose();
    else hideView(id);
  }

  /**
   * Take a view out of the window for good: its tab leaves, and so does its element.
   * @param {string} id the view
   */
  function removeView(id) {
    dropEmpty(takeTab(id));
    VIEWS[id]?.el.remove();
    delete VIEWS[id];
    renderWorkbench();
  }

  /**
   * Close the tab of a key: a file asks about unsaved text, a view is closed as its own rules say.
   * @param {string} key the tab
   */
  function closeKey(key) {
    if (pathOf(key)) closeTab(pathOf(key));
    else closeView(key);
  }

  /**
   * Show a tab of a group and give the group the keyboard.
   * @param {string} key the tab
   */
  function switchTab(key) {
    const group = groupOf(key);
    if (!group) return;
    group.active = key;
    focusGroup(group.id);
    const path = pathOf(key);
    if (path) {
      state.selected = path;
      renderTree();
      renderLevelSetter();
    }
    renderTabs();
    renderEditor();
  }

  /**
   * The shape of a node, without its sizes: the groups and the directions of the splits.
   * @param {Object} node the node
   * @returns {*} the shape, as plain data
   */
  function shapeOf(node) {
    return node.type === 'group' ? node.id : { axis: node.axis, children: node.children.map(shapeOf) };
  }

  /**
   * Make a group fill the whole workbench, or give the others their places back.
   * @param {string} id the group, the focused one when omitted
   */
  function toggleMaximize(id = focusedNode().id) {
    if (groups().length < 2) return;
    maximizedId = maximizedId === id ? '' : id;
    focusGroup(id);
    applyMaximize();
  }

  /**
   * Show the maximized group alone: its ancestors are marked, and the CSS hides what is beside them. Focus in another
   * group (a file opened elsewhere) gives the places back.
   */
  function applyMaximize() {
    if (maximizedId && (!findGroup(maximizedId) || (focusedId && focusedId !== maximizedId) || groups().length < 2)) maximizedId = '';
    const bench = $('workbench');
    for (const el of bench.querySelectorAll('.has-max, .is-max')) el.classList.remove('has-max', 'is-max');
    bench.classList.toggle('single', groups().length < 2);
    for (const group of groups()) {
      const frame = frameOf(group);
      const on = group.id === maximizedId;
      frame.el.classList.toggle('is-max', on);
      const button = frame.el.querySelector('.act-max');
      button.setAttribute('aria-pressed', String(on));
      button.title = on ? 'Restore group (double-click a tab)' : 'Maximize group (double-click a tab)';
      button.setAttribute('aria-label', on ? 'Restore group' : 'Maximize group');
      if (!on) continue;
      for (let el = frame.el.parentElement; el && el !== bench; el = el.parentElement) el.classList.add('has-max');
    }
  }

  /**
   * Draw the whole workbench: the tree when its shape changed, the tab strips, and the content of each group. The
   * tree is not drawn again for a change of tabs, so the editors keep the focus while the user types.
   */
  function renderWorkbench() {
    const shape = JSON.stringify(shapeOf(root));
    const reshaped = shape !== shownShape;
    if (reshaped) {
      shownShape = shape;
      const kept = new Set(groups().map((group) => group.id));
      for (const [id, frame] of [...frames]) {
        if (kept.has(id)) continue;
        // a view of a group that left the tree goes back to the store, so it is not lost
        for (const child of [...frame.viewPart.children]) $('view-store').append(child);
        frame.el.remove();
        frames.delete(id);
      }
      $('workbench').replaceChildren(buildNode(root));
      // the top node fills the workbench, whatever share it had inside a split that is gone
      $('workbench').firstElementChild.style.flex = '1 1 0px';
    }
    applyMaximize();
    renderTabs();
    renderEditor();
    // a new layout moves the frames, with the chats in them
    if (reshaped) showLatest($('workbench'));
    $('btn-term-strip').setAttribute('aria-pressed', String(hasKey('terminal')));
    saveWorkbench();
  }

  /**
   * Build the element of a node: a group's frame, or a split with its children and the splitters between them.
   * @param {Object} node the node
   * @returns {HTMLElement} the element
   */
  function buildNode(node) {
    if (node.type === 'group') return frameOf(node).el;
    const el = document.createElement('div');
    el.className = `split split-${node.axis}`;
    node.children.forEach((child, index) => {
      if (index) el.append(splitter(node, el, index));
      el.append(buildNode(child));
    });
    applySizes(el, node);
    return el;
  }

  /**
   * Give each child of a split its share of the space.
   * @param {HTMLElement} el the element of the split
   * @param {Object} node the split
   */
  function applySizes(el, node) {
    // the splitters are not children with a share
    const parts = [...el.children].filter((child) => !child.classList.contains('sash'));
    parts.forEach((part, index) => { part.style.flex = `${node.sizes[index]} 1 0px`; });
  }

  /**
   * The splitter between two children of a split: dragging moves the border, double click gives every child the same.
   * @param {Object} node the split
   * @param {HTMLElement} el the element of the split
   * @param {number} index the index of the child after the splitter
   * @returns {HTMLElement} the splitter
   */
  function splitter(node, el, index) {
    const vertical = node.axis === 'row';
    const sash = document.createElement('div');
    sash.className = `sash ${vertical ? 'v' : 'h'}`;
    sash.setAttribute('role', 'separator');
    sash.setAttribute('aria-orientation', vertical ? 'vertical' : 'horizontal');
    sash.addEventListener('pointerdown', (event) => {
      event.preventDefault();
      // capture keeps the drag going when the pointer leaves the thin splitter
      try { sash.setPointerCapture(event.pointerId); } catch (error) { /* a synthetic pointer */ }
      const start = vertical ? event.clientX : event.clientY;
      const box = el.getBoundingClientRect();
      const total = vertical ? box.width : box.height;
      const pair = node.sizes[index - 1] + node.sizes[index];
      const before = node.sizes[index - 1];
      sash.classList.add('dragging');
      document.body.classList.add('resizing', vertical ? 'v' : 'h');
      const move = (moved) => {
        const delta = ((vertical ? moved.clientX : moved.clientY) - start) / total;
        const first = Math.min(pair - MIN_SHARE, Math.max(MIN_SHARE, before + delta));
        node.sizes[index - 1] = first;
        node.sizes[index] = pair - first;
        applySizes(el, node);
      };
      const stop = () => {
        sash.removeEventListener('pointermove', move);
        sash.removeEventListener('pointerup', stop);
        sash.removeEventListener('pointercancel', stop);
        sash.classList.remove('dragging');
        document.body.classList.remove('resizing', 'v', 'h');
        saveWorkbench();
      };
      sash.addEventListener('pointermove', move);
      sash.addEventListener('pointerup', stop);
      sash.addEventListener('pointercancel', stop);
    });
    sash.addEventListener('dblclick', () => {
      node.sizes = node.sizes.map(() => 1 / node.sizes.length);
      applySizes(el, node);
      saveWorkbench();
    });
    return sash;
  }

  /**
   * Draw every group's content: the editor or the model's view of its file, or the view it shows.
   * @returns {Promise<void>} when all groups are drawn
   */
  async function renderEditor() {
    await Promise.all(groups().map(drawGroup));
  }

  /**
   * Move the views out of a group's view part, into the store, which keeps them on the page but hidden.
   * @param {Object} frame the frame of the group
   */
  function moveViewsOut(frame) {
    for (const child of [...frame.viewPart.children]) $('view-store').append(child);
  }

  /**
   * Draw one group: its active tab. A file shows the path, the banner, and the editor or the model's view of it. A
   * view moves into the group, and its `onShow` runs when it arrives.
   * @param {Object} group the group
   */
  async function drawGroup(group) {
    const frame = frameOf(group);
    const key = group.active;
    const path = pathOf(key);
    const tab = path ? state.tabs.find((item) => item.path === path) : null;
    const view = key && !tab ? VIEWS[key] : null;
    frame.empty.hidden = group.tabs.length > 0;
    frame.filePart.hidden = !tab;
    frame.viewPart.hidden = !view;

    // a view arrives once; the view that was shown here before goes back to the store
    if (view) {
      if (view.el.parentElement !== frame.viewPart) {
        moveViewsOut(frame);
        frame.viewPart.append(view.el);
        showLatest(view.el);
        if (view.onShow) view.onShow();
      }
    } else moveViewsOut(frame);
    if (!tab || !tab.viewer) frame.viewer.close();
    if (!tab) return;

    frame.crumbs.textContent = `${state.project} / ${tab.path}`;
    drawBanner(frame, tab);

    // a script has its Run button, for keyboards where macOS keeps the function keys
    frame.btnRun.hidden = !RUNNABLE.test(tab.path);
    frame.btnRun.onclick = () => runActive(false, tab.path);

    // a csv or tsv file can be shown as a table; a workbook has no text, so it is always shown as one
    const asTable = showsTable(tab);
    frame.btnTable.hidden = Boolean(tab.viewer) || !TEXT_TABLE_EXTENSIONS.includes(extensionOf(tab.path));
    frame.btnTable.setAttribute('aria-pressed', String(asTable));

    // the real file is edited, as text or as a table; the model's view is read-only
    const inViewer = Boolean(tab.viewer) && !state.view;
    frame.editorEl.hidden = state.view || asTable || inViewer;
    frame.viewerEl.hidden = !inViewer;
    frame.modelEl.hidden = !state.view;
    frame.tableEl.hidden = !asTable;
    if (asTable || inViewer) frame.legend.hidden = true;
    frame.btnView.setAttribute('aria-pressed', String(state.view));
    if (state.view) await refreshView(group);
    else if (inViewer) await frame.viewer.show(tab);
    else if (asTable) await drawTable(frame, tab);
    else frame.editor.show(tab.path, tab.text, tab.read_only);
  }

  /**
   * Draw the tab strip of every group: a tab per file, with its level chip and a dot when it has unsaved changes,
   * and a tab per view.
   */
  function renderTabs() {
    // where each tab is now, so the tabs can slide to their new places
    const before = new Map();
    for (const el of document.querySelectorAll('.group-tabs .tab')) {
      before.set(`${el.closest('.editor-group')?.dataset.group}|${el.dataset.key}`, el.getBoundingClientRect().left);
    }
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    for (const group of groups()) {
      const frame = frameOf(group);
      frame.el.dataset.group = group.id;
      const tabs = group.tabs.map((key) => tabElement(group, key)).filter(Boolean);
      frame.strip.replaceChildren(...tabs);
      frame.el.querySelector('.act-split').disabled = !tabs.length;
      for (const tab of tabs) {
        const from = before.get(`${group.id}|${tab.dataset.key}`);
        if (calm || !tab.animate) continue;
        if (from === undefined) {
          if (before.size) tab.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 140, easing: 'ease-out' });
          continue;
        }
        const shift = from - tab.getBoundingClientRect().left;
        if (Math.abs(shift) > 1) tab.animate([{ transform: `translateX(${shift}px)` }, { transform: 'none' }], { duration: 180, easing: 'cubic-bezier(0.16, 1, 0.3, 1)' });
      }
      // a tab that just became the active one is brought into view in a long strip
      if (frame.lastActive !== group.active) {
        frame.lastActive = group.active;
        const active = tabs.find((tab) => tab.dataset.key === group.active);
        if (active) {
          const left = active.offsetLeft;
          const right = left + active.offsetWidth;
          if (left < frame.strip.scrollLeft) frame.strip.scrollLeft = left;
          else if (right > frame.strip.scrollLeft + frame.strip.clientWidth) frame.strip.scrollLeft = right - frame.strip.clientWidth;
        }
      }
    }
  }

  /**
   * Build the tab of one key in one group.
   * @param {Object} group the group
   * @param {string} key the file or the view
   * @returns {HTMLElement|null} the tab, or null when the key has nothing to show
   */
  function tabElement(group, key) {
    // a tab can be dragged to another group or to another place in this one
    const path = pathOf(key);
    const tab = path ? state.tabs.find((item) => item.path === path) : null;
    const view = VIEWS[key];
    if (!tab && !view) return null;
    // an edited preview is kept from then on, also after it is saved
    if (tab && tab.text !== tab.saved) tab.preview = false;
    const active = group.active === key;
    const name = path ? path.split('/').pop() : view.title;
    const label = [h('span', { text: name })];
    if (tab) {
      label.push(h('span', { class: 'chip-level', text: String(tab.level), title: `Level ${tab.level} · ${levelName(tab.level)}\n${LEVEL_TEXTS[tab.level]}` }));
      label.push(h('span', { class: 'dirty' }, tab.text !== tab.saved ? [icon('dot', 10)] : []));
    }
    return h('div', {
      class: `tab${tab ? ` lv${tab.level}` : ' view-tab-item'}${active ? ' active' : ''}${tab?.preview ? ' preview' : ''}`,
      'data-key': key, role: 'presentation', on: { contextmenu: (event) => tabMenu(event, key) },
    }, [
      h('button', {
        class: 'tab-btn', title: tab ? `${path}\nLevel ${tab.level} · ${levelName(tab.level)}\nThe model: ${LEVEL_TEXTS[tab.level]}${tab.preview ? '\nPreview: double click to keep it open' : ''}` : view.title, draggable: 'true', role: 'tab', 'aria-selected': String(active),
        on: {
          click: () => tabClicked(group, key),
          dragstart: (event) => startTabDrag(event, key),
          dragend: endTabDrag,
        },
      }, label),
      h('button', {
        class: 'icon-btn', 'aria-label': `Close ${name}`, title: closeTitle(key),
        on: { click: () => closeKey(key) },
      }, [icon('close', 16)]),
    ]);
  }

  // the last click on a tab or a file row, to see a double click even when the first one redraws it
  let lastClick = { key: '', at: 0 };

  /**
   * Note a click and tell whether it is the second one on the same thing soon after the first.
   * @param {string} key what was clicked
   * @returns {boolean} true for a double click
   */
  function clickedTwice(key) {
    const now = Date.now();
    const twice = lastClick.key === key && now - lastClick.at < 400;
    lastClick = twice ? { key: '', at: 0 } : { key, at: now };
    return twice;
  }

  /**
   * A click shows the tab; a second click on it soon after keeps a preview open, or else maximizes its group and gives
   * the places back.
   * @param {Object} group the group of the tab
   * @param {string} key the tab
   */
  function tabClicked(group, key) {
    const twice = clickedTwice(key);
    switchTab(key);
    if (!twice) return;
    if (isPreview(key)) pinTab(key);
    else toggleMaximize(group.id);
  }

  /**
   * Open the right-click menu of a tab.
   * @param {MouseEvent} event the right click
   * @param {string} key the tab
   */
  function tabMenu(event, key) {
    event.preventDefault();
    closeMenu();
    const entry = (label, action) => h('button', {
      class: 'ctx-item', role: 'menuitem', on: { click: () => { closeMenu(); action(); } },
    }, [label]);
    const items = [entry('Close', () => closeKey(key))];
    if (isPreview(key)) items.push(entry('Keep open', () => pinTab(key)));
    items.push(entry('Close All', closeAll));
    showFloatingMenu(items, { x: event.clientX, y: event.clientY }, { onEscape: () => focusTab(key) });
  }

  /**
   * Close every tab of the window, each one as its own rules say: a file with unsaved changes asks first.
   */
  function closeAll() {
    // the list is taken first, because closing changes the groups
    for (const key of groups().flatMap((group) => group.tabs)) closeKey(key);
  }

  /**
   * What closing a tab does, for its tooltip: a view comes back from the View menu, and a chat closes its tab.
   * @param {string} key the tab
   * @returns {string} the text
   */
  function closeTitle(key) {
    if (pathOf(key)) return 'Close';
    return VIEWS[key]?.onClose ? 'Close this tab' : 'Close (reopen it from the View menu)';
  }

  /**
   * Put the keyboard focus on the button of a tab.
   * @param {string} key the tab
   */
  function focusTab(key) {
    const tab = [...document.querySelectorAll('.tab')].find((item) => item.dataset.key === key);
    if (tab) tab.querySelector('.tab-btn').focus();
  }

  /**
   * Arrow keys, Home and End move between the tabs of a strip, and show the tab they reach.
   * @param {KeyboardEvent} event the key
   */
  function tabKey(event) {
    const button = event.target.closest('.tab-btn');
    if (!button || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = [...button.closest('.group-tabs').querySelectorAll('.tab-btn')];
    const last = buttons.length - 1;
    const at = buttons.indexOf(button);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? last : event.key === 'ArrowRight' ? (at + 1) % (last + 1) : (at + last) % (last + 1);
    event.preventDefault();
    const key = buttons[next].closest('.tab').dataset.key;
    switchTab(key);
    focusTab(key);
  }

  /**
   * The same keys for the tabs of a chat: the conversation and the detail.
   * @param {KeyboardEvent} event the key
   */
  function subTabKey(event) {
    const button = event.target.closest('.chat-bar .sub-tab');
    if (!button || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = [...button.parentElement.querySelectorAll('.sub-tab')];
    const last = buttons.length - 1;
    const at = buttons.indexOf(button);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? last : event.key === 'ArrowRight' ? (at + 1) % (last + 1) : (at + last) % (last + 1);
    event.preventDefault();
    buttons[next].focus();
    setChatTab(button.closest('.chat-pane').dataset.chat, buttons[next].dataset.sub);
  }

  /**
   * Move the shown tab of the group with the keyboard to another place, as a drag would: into the next or the previous
   * group, or into a new group on its right or below it.
   * @param {string} where `next`, `previous`, `right` or `down`
   */
  function moveActive(where) {
    const from = focusedNode();
    const key = from.active;
    if (!key) return;
    const list = groups();
    if (where === 'right' || where === 'down' || list.length < 2) {
      moveTab(key, from, { zone: where === 'down' ? 'bottom' : 'right', before: null });
    } else {
      const step = where === 'next' ? 1 : -1;
      moveTab(key, list[(list.indexOf(from) + step + list.length) % list.length], { zone: 'center', before: null });
    }
    focusTab(key);
  }

  /**
   * Draw the banner that says what the model can do with a file at its level.
   * @param {Object} frame the frame of the group
   * @param {Object} tab the file it shows
   */
  function drawBanner(frame, tab) {
    // the level says what the model sees; the viewer itself says why a file cannot be edited here
    frame.bannerEl.className = `banner lv${tab.level}`;
    frame.bannerChip.textContent = String(tab.level);
    const asTable = showsTable(tab);
    frame.bannerText.textContent = (!asTable && !tab.viewer && tab.message) || `${levelName(tab.level)}: ${LEVEL_TEXTS[tab.level]}`;
    frame.bannerMode.textContent = state.view && tab.level !== 1
      ? `Read-only · what leaves this computer (${isWorkbook(tab.path) ? 'the saved file' : 'with your unsaved changes'})`
      : asTable ? `${tableMode(tab)} · only you see these values`
        : tab.viewer ? 'The real file · only you see this'
        : `${tab.read_only ? 'Read-only' : 'Editing the real file'}${tab.level === 1 ? ' · never sent to the model' : ''}`;
  }

  /**
   * Draw the banner of every group that shows a file.
   */
  function renderBanner() {
    for (const group of groups()) {
      const tab = state.tabs.find((item) => item.path === pathOf(group.active));
      if (tab) drawBanner(frameOf(group), tab);
    }
  }

  // the files the table view can show: text tables, which also have an editor, and workbooks, which have none
  const TEXT_TABLE_EXTENSIONS = ['csv', 'tsv'];
  const WORKBOOK_EXTENSIONS = ['xlsx', 'xls'];
  // how many changes of a table can be undone
  const MAX_TABLE_STEPS = 50;

  /**
   * The extension of a file, in lower case.
   * @param {string} path the file
   * @returns {string} the extension without the dot, or an empty string
   */
  function extensionOf(path) {
    const name = path.split('/').pop();
    return name.includes('.') ? name.split('.').pop().toLowerCase() : '';
  }

  /**
   * Tell whether a file is shown as a table now: a workbook always, a text table when the table view is on, and
   * neither while the model's view is on.
   * @param {Object} tab the file
   * @returns {boolean} true when the table view is shown
   */
  function showsTable(tab) {
    if (state.view || tab.viewer) return false;
    return isWorkbook(tab.path) || (state.table && TEXT_TABLE_EXTENSIONS.includes(extensionOf(tab.path)));
  }

  /**
   * Tell whether a file is a workbook. It has no text, so the text of its tab holds its changes not saved yet: it is
   * empty when there are none, and only Python reads it.
   * @param {string} path the file
   * @returns {boolean} true for a workbook
   */
  function isWorkbook(path) {
    return WORKBOOK_EXTENSIONS.includes(extensionOf(path));
  }

  /**
   * Say whether a table can be changed, once Python has read it.
   * @param {Object} tab the file
   * @returns {string} the words for its banner
   */
  function tableMode(tab) {
    const reason = tab.table?.view.read_only;
    return reason ? `Read-only: ${reason}` : reason === '' ? 'Editing the real file' : 'The real values';
  }

  /**
   * Fill the table view of a group with its file, unsaved changes included. The values are the real ones and stay in
   * the window: nothing of this is sent to the model.
   * @param {Object} frame the frame of the group
   * @param {Object} tab the file
   */
  async function drawTable(frame, tab) {
    // read it only when the text changed since the last time; an answer that arrives too late is dropped
    const token = ++frame.token;
    if (!tab.table || tab.table.stale || tab.table.text !== tab.text) {
      if (frame.tableView.shown() !== tab.path) frame.tableView.note('Reading the table…');
      const text = tab.text;
      const view = await call('table_view', tab.path, text !== tab.saved ? text : null);
      if (token !== frame.token) return;

      // the same content keeps the table that is on screen
      const same = tab.table && JSON.stringify(tab.table.view) === JSON.stringify(view);
      tab.table = { text, view: same ? tab.table.view : view };
    }

    // a file that cannot be read as a table says why; changes that do not apply any more can be dropped
    const { view } = tab.table;
    drawBanner(frame, tab);
    if (view.error) {
      frame.tableView.note(view.error, isWorkbook(tab.path) && tab.text !== tab.saved ? h('button', {
        type: 'button', class: 'danger-btn', text: 'Discard my changes',
        on: { click: () => { tab.text = tab.saved; tab.steps = null; renderTabs(); renderEditor(); } },
      }) : undefined);
    } else frame.tableView.show(tab.path, view);
  }

  /**
   * Do something with a tab after what is already going on with its table, so that two quick changes never start
   * from the same text and a save never misses the last one.
   * @param {Object} tab the file
   * @param {function(): Promise} work what to do
   * @returns {Promise} the result of the work
   */
  function afterTableWork(tab, work) {
    const result = (tab.work || Promise.resolve()).then(work);
    tab.work = result.catch(() => {});
    return result;
  }

  /**
   * Make one change to a table, kept as unsaved text like a change in the editor.
   * @param {string} path the file
   * @param {Object} edit the change, for `edit_table`
   * @returns {Promise<boolean>} whether the table changed
   */
  async function editTable(path, edit) {
    const tab = state.tabs.find((item) => item.path === path);
    if (!tab) return false;
    return afterTableWork(tab, async () => {
      // Python makes the change and gives back the new text with its table
      const before = tab.text;
      const result = await call('edit_table', path, before, edit);
      if (failed(result) || tab.text !== before) return false;
      if (result.state === before) return true;

      // one more step to undo; what was undone before cannot be done again
      const steps = tab.steps || { undo: [], redo: [] };
      steps.undo = [...steps.undo, { from: before, to: result.state }].slice(-MAX_TABLE_STEPS);
      steps.redo = [];
      tab.steps = steps;
      tab.text = result.state;
      tab.table = { text: tab.text, view: result.view };
      renderTabs();
      await renderEditor();
      return true;
    });
  }

  /**
   * Find the next change to undo or redo. A text changed elsewhere, in the editor or on disk, makes it void.
   * @param {Object} tab the file
   * @param {string} name `undo` or `redo`
   * @returns {string|null} the text to go to, or null
   */
  function tableStep(tab, name) {
    const step = tab?.steps?.[name].at(-1);
    if (!step) return null;
    const [here, there] = name === 'undo' ? [step.to, step.from] : [step.from, step.to];
    return here === tab.text ? there : null;
  }

  /**
   * Tell whether a change of a table can be undone or done again.
   * @param {string} path the file
   * @param {string} name `undo` or `redo`
   * @returns {boolean} true when it can
   */
  function canStepTable(path, name) {
    return tableStep(state.tabs.find((item) => item.path === path), name) !== null;
  }

  /**
   * Undo the last change of a table, or do again the last one undone.
   * @param {string} path the file
   * @param {string} name `undo` or `redo`
   */
  async function stepTable(path, name) {
    const tab = state.tabs.find((item) => item.path === path);
    if (!tab) return;
    await afterTableWork(tab, async () => {
      const text = tableStep(tab, name);
      if (text === null) return;
      tab.steps[name === 'undo' ? 'redo' : 'undo'].push(tab.steps[name].pop());
      tab.text = text;
      renderTabs();
      await renderEditor();
    });
  }

  // what the legend of the model's view says when no value was replaced, by the level of the file: a Structure only file
  // is never sent as it is, even with nothing to mask, so "No changes" would contradict its banner
  const NO_CHANGE_TEXTS = {
    1: 'Never sent',
    2: 'Replaced by its structure: no values leave this computer',
    3: 'Nothing to mask: sent as it is',
    4: 'Sent as it is; secrets would still be masked',
  };

  /**
   * Fill the model's view of a group: the text as the model receives it, each masked value replaced by its
   * placeholder chip. The original value is only in the tooltip of the chip, and never leaves this computer.
   * @param {Object} frame the frame of the group
   * @param {string} path the file shown
   * @param {Object} result the answer of `model_view`
   * @returns {string|undefined} the text shown, when it is a segmented view
   */
  function drawModelView(frame, path, result) {
    // a message (never sent, error) is plain text with no legend
    const legend = frame.legend;
    clear(legend);
    legend.hidden = result.kind !== 'segments';
    if (result.kind !== 'segments') {
      frame.modelView.show('', result.error || result.text, []);
      return;
    }

    // plain text stays as it is, and each masked value is replaced by the placeholder the model gets
    const counts = {};
    const marks = [];
    let shown = '';
    for (const part of result.segments) {
      if (!part.placeholder) {
        shown += part.text;
        continue;
      }
      counts[part.level] = (counts[part.level] || 0) + 1;
      marks.push({
        from: shown.length, to: shown.length + part.placeholder.length, level: part.level,
        title: `Original: ${part.original} (local only)`,
      });
      shown += part.placeholder;
    }
    frame.modelView.show(path, shown, marks);

    // the legend counts the changes by level
    const total = Object.values(counts).reduce((sum, number) => sum + number, 0);
    legend.append(h('span', { text: total ? `${total} ${total === 1 ? 'change' : 'changes'}` : NO_CHANGE_TEXTS[levelOf(path)] }));
    for (const level of [1, 2, 3, 4]) {
      if (counts[level]) legend.append(h('span', { class: `lv${level} legend-item`, text: `${levelName(level)} ${counts[level]}` }));
    }
    if (total) legend.append(h('span', { class: 'dim', text: 'Hover a placeholder to see the original.' }));
    return shown;
  }

  /**
   * Ask Python for the model's view of a group's file and show it, when that view is on.
   * @param {Object} group the group
   */
  async function refreshView(group) {
    // ignore an answer that arrives after the user moved on; the text that is not saved yet is used too
    const frame = frameOf(group);
    const tab = state.tabs.find((item) => item.path === pathOf(group.active));
    if (!state.view || !tab) return;
    const token = ++frame.token;
    // a file seen for the first time says what is going on, instead of an empty pane
    if (frame.shownPath !== tab.path) frame.modelView.show('', 'Masking this file: finding names, IBANs and secrets…', []);
    const result = await call('model_view', tab.path, tab.text !== tab.saved && !isWorkbook(tab.path) ? tab.text : null);
    if (token !== frame.token) return;
    frame.shownPath = tab.path;
    drawModelView(frame, tab.path, result);
  }

  /**
   * Refresh the model's view of every group.
   * @returns {Promise<void>} when all the views are drawn
   */
  function refreshAllViews() {
    return Promise.all(groups().map((group) => refreshView(group)));
  }

  /**
   * Refresh the model's view a moment after the last keystroke, so typing does not send a request per key.
   */
  function scheduleView() {
    // restart the timer at every keystroke; the answers of older requests are dropped by `refreshView`
    clearTimeout(state.viewTimer);
    state.viewTimer = setTimeout(refreshAllViews, VIEW_DEBOUNCE_MILLISECONDS);
  }

  /**
   * Decide what the masking indicator of the status bar says. One thing is shown at a time, the most specific first,
   * and each says what it is doing: a missing detector, the models loading, text being masked for the model, or the
   * background pass over the files of the project.
   * @param {*} result the result of `analysis_status`
   * @returns {{hidden: boolean, warn: boolean, loading: boolean, share: number, label: string, title: string}}
   */
  function describeAnalysis(result) {
    const ok = !result.error;
    const idle = { hidden: true, warn: false, loading: false, share: 1, label: '', title: '' };
    if (!ok) return idle;

    // a detector that is missing is the one thing the user must act on
    if (result.warning) return { ...idle, hidden: false, warn: true, label: result.warning, title: result.warning };

    // the models load once per session, the first time something needs them
    if (result.loading) {
      return {
        ...idle, hidden: false, loading: true, label: 'Loading models…',
        title: 'Loading the models that find names, places and organizations.\nThis happens once, when the app first needs them.',
      };
    }

    // a text that is about to go to the model, counted in characters
    if (result.total > 0 && result.finished < result.total) {
      const share = result.finished / result.total;
      return {
        ...idle, hidden: false, share, label: `Masking text ${Math.round(share * 100)}%`,
        title: 'Finding names, IBANs and secrets in the text that is about to go to the model.',
      };
    }

    // the files of the project, prepared in the background; it waits while the model answers
    if (result.files_total > 0) {
      const share = result.files_finished / result.files_total;
      const count = `${result.files_finished}/${result.files_total}`;
      return {
        ...idle, hidden: false, share, label: result.paused ? `Preparing files ${count} · paused` : `Preparing files ${count}`,
        title: 'Getting the files of this project ready in the background: finding names, IBANs and secrets, '
          + 'so the model can read them quickly.\nNothing is sent. It pauses while the model answers.',
      };
    }
    return idle;
  }

  /**
   * Show what the masking is doing in the status bar, and nothing when it is idle.
   */
  async function pollAnalysis() {
    // only counts are shown; the loop ends when the folder is closed
    if (state.closing) return;
    const view = describeAnalysis(await call('analysis_status'));
    const box = $('st-analysis');
    box.hidden = view.hidden;
    box.classList.toggle('warn', view.warn);
    box.classList.toggle('loading', view.loading);
    box.querySelector('.fill').style.width = `${Math.round(view.share * 100)}%`;
    box.querySelector('.label').textContent = view.label;
    box.title = view.title;
    setTimeout(pollAnalysis, ANALYSIS_POLL_MILLISECONDS);
  }

  /**
   * The file shown in the group with the keyboard.
   * @returns {Object|undefined} the file, or undefined when the group shows a view or nothing
   */
  function activeTab() {
    const group = focusedNode();
    return group && state.tabs.find((tab) => tab.path === pathOf(group.active));
  }

  /**
   * Save a file, with the real values.
   * @param {Object} tab the file, the active one when it is not given
   */
  async function saveActive(tab = activeTab()) {
    // a cell being written is part of the file
    if (!tab) return;
    for (const frame of frames.values()) if (frame.tableView.shown() === tab.path) frame.tableView.commit();
    await afterTableWork(tab, async () => {
      // read-only files are never written; a workbook has no text to edit, but its table may have changes
      const text = tab.text;
      if (tab.read_only && text === tab.saved) return;
      let result = await call('save_file', tab.path, text, tab.version);

      // someone else wrote the file since it was opened: the user chooses which text stays
      if (result.conflict) {
        const choice = await askDialog(`${tab.path} changed on disk`, {
          text: 'The model or another program wrote this file after you opened it. Overwrite replaces that version with yours. Reload drops your unsaved changes.',
          ok: 'Overwrite', other: 'Reload', danger: true,
        });
        if (choice === 'other') { await reloadTab(tab); tab.steps = null; renderTabs(); await renderEditor(); }
        if (choice !== true) return;
        result = await call('save_file', tab.path, text);
      }
      if (failed(result)) return;
      tab.version = result.version;

      // the changes of a workbook are in the file now, and start again from there
      if (isWorkbook(tab.path)) Object.assign(tab, { text: '', steps: null, table: tab.table && { ...tab.table, text: '', stale: true } });
      else tab.saved = text;
      // the rules of the project decide the level of every file, so the tree and the open tabs take the new ones
      if (tab.path === '.ombria.toml') await loadTree();
      renderTabs();
      await renderEditor();
    });
    await refreshAllViews();
  }

  /**
   * Read an open file again from the disk. Its unsaved changes are dropped.
   * @param {Object} tab the file
   * @param {boolean} onlyClean true to leave the file alone when the user began to edit it meanwhile
   */
  async function reloadTab(tab, onlyClean = false) {
    const opened = await call('open_file', tab.path);
    if (opened.error || (onlyClean && tab.text !== tab.saved)) return;
    Object.assign(tab, opened, { saved: opened.text });
    // a table is read again too: the text of a workbook says nothing about its content
    if (tab.table) tab.table.stale = true;
  }

  /**
   * Reload the open files that have no unsaved changes, because the agent may have changed them.
   */
  async function reloadCleanTabs() {
    // a file the user is editing is never replaced
    for (const tab of state.tabs) {
      if (tab.text === tab.saved) await reloadTab(tab, true);
    }
    renderTabs();
    await renderEditor();
  }

  /**
   * Begin dragging a tab, a file or a view. The key travels under its own type, so no editor takes it as text.
   * @param {DragEvent} event the drag start
   * @param {string} key the tab
   */
  function startTabDrag(event, key) {
    draggedTab = key;
    event.currentTarget.closest('.tab')?.classList.add('dragging');
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData(TAB_DRAG_TYPE, key);
  }

  /**
   * Forget the drag and clear every group's marks.
   */
  function endTabDrag() {
    draggedTab = null;
    for (const el of document.querySelectorAll('.tab.dragging')) el.classList.remove('dragging');
    for (const group of groups()) showDropZone(frameOf(group), null);
  }

  /**
   * Say where a drop lands in a group: on the tab strip (before a tab, or at the end), on one side (a new group), or
   * in the middle (the group).
   * @param {Object} frame the frame of the group
   * @param {DragEvent} event the drag event
   * @returns {{zone: string, before: (string|null)}} the place
   */
  function dropZone(frame, event) {
    // over the tab strip, the tab goes before the tab it is dropped on
    if (frame.head.contains(event.target)) {
      // the left half of a tab puts the dragged one before it, the right half after it
      const tab = event.target.closest('[data-key]');
      if (!tab) return { zone: 'strip', before: null };
      const box = tab.getBoundingClientRect();
      if (event.clientX < box.left + box.width / 2) return { zone: 'strip', before: tab.dataset.key };
      const next = tab.nextElementSibling;
      return { zone: 'strip', before: next ? next.dataset.key : null };
    }

    // over the body, the outer quarters split the group and the middle joins it
    const box = frame.el.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width;
    const y = (event.clientY - box.top) / box.height;
    if (x < 0.25) return { zone: 'left', before: null };
    if (x > 0.75) return { zone: 'right', before: null };
    if (y < 0.25) return { zone: 'top', before: null };
    if (y > 0.75) return { zone: 'bottom', before: null };
    return { zone: 'center', before: null };
  }

  /**
   * Mark where a dragged tab would land in a group, or unmark it.
   * @param {Object} frame the frame of the group
   * @param {{zone: string}|null} place the place from `dropZone`, or null to clear it
   */
  function showDropZone(frame, place) {
    for (const name of DROP_ZONES) frame.el.classList.remove(`drop-${name}`);
    for (const el of frame.strip.querySelectorAll('.drop-before, .drop-after')) el.classList.remove('drop-before', 'drop-after');
    if (!place) return;
    if (place.zone !== 'strip') {
      frame.el.classList.add(`drop-${place.zone}`);
      return;
    }
    // a bar shows the place between two tabs, or after the last one
    const tabs = [...frame.strip.children];
    const target = tabs.find((tab) => tab.dataset.key === place.before);
    if (target) target.classList.add('drop-before');
    else if (tabs.length) tabs[tabs.length - 1].classList.add('drop-after');
  }

  /**
   * Accept tab drags on a group. The listeners run in the capture phase, before the editor, which would otherwise
   * insert the dragged text.
   * @param {Object} group the group
   * @param {Object} frame the frame of the group
   */
  function wireGroupDrops(group, frame) {
    const el = frame.el;
    el.addEventListener('dragover', (event) => {
      if (!draggedTab) return;
      event.preventDefault();
      event.stopPropagation();
      showDropZone(frame, dropZone(frame, event));
    }, true);
    el.addEventListener('dragleave', (event) => {
      if (!el.contains(event.relatedTarget)) showDropZone(frame, null);
    }, true);
    el.addEventListener('drop', (event) => {
      if (!draggedTab) return;
      event.preventDefault();
      event.stopPropagation();
      const place = dropZone(frame, event);
      const key = draggedTab;
      endTabDrag();
      moveTab(key, group, place);
    }, true);
  }

  /**
   * Close a file, asking first when it has unsaved changes. Its group closes too when it was the last tab there.
   * @param {string} path the file
   */
  function closeTab(path) {
    // unsaved text is not lost silently
    const tab = state.tabs.find((item) => item.path === path);
    if (tab && tab.text !== tab.saved && !window.confirm(`Close ${tab.path} without saving?`)) return;
    dropEmpty(discardTab(path));
    renderWorkbench();
  }

  /**
   * Forget an open file: its tab, its text and its editor state. The caller draws the workbench again.
   * @param {string} path the file
   * @returns {Object|null} the group it left
   */
  function discardTab(path) {
    const group = takeTab(fileKey(path));
    for (const frame of frames.values()) frame.editor.forget(path);
    const at = state.tabs.findIndex((item) => item.path === path);
    if (at >= 0) state.tabs.splice(at, 1);
    return group;
  }

  /**
   * Called by the editor of any group after an edit: the text is kept in the file's tab.
   * @param {string} path the file
   * @param {string} text the new text
   */
  function editorChanged(path, text) {
    const tab = state.tabs.find((item) => item.path === path);
    if (!tab) return;
    tab.text = text;
    renderTabs();
    if (state.view) scheduleView();
  }

  // the walkthrough that guides the classification of the files: it uses the same calls as the explorer
  const walkthrough = createWalkthrough({
    el: $('welcome-pane'),
    h,
    clear,
    levels: () => LEVELS,
    tree: () => state.tree,
    project: () => state.project,
    setLevel: (node, value) => chooseLevel(node, value),
    openAsModel: async (path) => {
      state.view = true;
      state.table = false;
      await openTab(path);
      renderEditor();
    },
    openFlow: async () => failed(await call('open_flow')),
    openChat: () => {
      showView('chat');
      setChatTab('chat', 'chat');
      $('prompt').focus();
    },
    showAtStartup: () => state.preferences.show_walkthrough !== false,
    setShowAtStartup: async (value) => {
      state.preferences.show_walkthrough = value;
      const saved = await call('set_preference', 'show_walkthrough', value);
      if (!saved.error) Object.assign(state.preferences, saved.preferences);
    },
  });

  // the views the user can open: the title, the element that holds them, and what to do when they are shown or closed
  const VIEWS = {
    welcome: { title: 'Get started', el: $('welcome-pane'), onShow: () => walkthrough.render() },
    chat: { title: 'Chat', el: $('view-chat'), onShow: () => activateChat('chat') },
    terminal: { title: 'Terminal', el: $('terminal-panel'), onShow: () => { focusActiveTerminal(state.focusTerminal); state.focusTerminal = false; } },
    runs: { title: 'Model runs', el: $('runs-pane'), onShow: () => refreshRuns() },
  };

  /**
   * Go back to a new install's layout: the files stay open beside the chat, and the terminal is closed.
   */
  function resetViews() {
    root = defaultWorkbench(state.tabs.map((tab) => fileKey(tab.path)));
    renderWorkbench();
  }

  // ---------------------------------------------------------------- menu bar


  // ---------------------------------------------------------------- the text of the files

  // The fonts a file can be shown with: all of them come with the computer. Python keeps the same ids and sizes in
  // preferences.py.
  const FILE_FONTS = {
    system: ['System mono', 'var(--mono)'],
    menlo: ['Menlo', 'Menlo, var(--mono)'],
    monaco: ['Monaco', 'Monaco, var(--mono)'],
    courier: ['Courier New', '"Courier New", var(--mono)'],
    sans: ['System sans, not monospaced', 'var(--sans)'],
    serif: ['Georgia, not monospaced', 'Georgia, serif'],
  };
  const FILE_SIZE = { min: 9, normal: 13, max: 32 };
  // + is a shifted = on some keyboards, so both make the text larger
  const FILE_SIZE_KEYS = { '+': 1, '=': 1, '-': -1, 0: 0 };
  let fileTextTimer = 0;

  /**
   * Draw the files with the chosen font and size: the editor, the model's view and the tables.
   */
  function applyFileText() {
    // the height of a line follows the size, in whole pixels so the lines stay sharp
    const { file_font: font, file_font_size: size } = state.preferences;
    const root = document.documentElement.style;
    root.setProperty('--file-font', FILE_FONTS[font][1]);
    root.setProperty('--file-size', `${size}px`);
    root.setProperty('--file-line', `${Math.round(size * 1.54)}px`);
    remeasureEditors();
  }

  /**
   * Change the font or the size of the files, and keep the choice for the next time.
   * @param {string} name `file_font` or `file_font_size`
   * @param {string|number} value the new value
   */
  function setFileText(name, value) {
    // the change is drawn at once; the file is written after the last of many quick presses
    state.preferences[name] = value;
    applyFileText();
    clearTimeout(fileTextTimer);
    fileTextTimer = setTimeout(async () => {
      for (const key of ['file_font', 'file_font_size']) failed(await call('set_preference', key, state.preferences[key]));
    }, 400);
  }

  /**
   * Make the shown file larger or smaller: the text of the files, or the picture when the file is one.
   * @param {number} change 1 for larger, -1 for smaller, 0 for the normal size
   */
  function resizeFile(change) {
    const tab = activeTab();
    if (tab && tab.viewer) { frames.get(focusedNode().id).viewer.zoomBy(change); return; }
    const size = change ? state.preferences.file_font_size + change : FILE_SIZE.normal;
    setFileText('file_font_size', Math.min(FILE_SIZE.max, Math.max(FILE_SIZE.min, size)));
  }

  /**
   * The entries that choose the font of the files, the one in use marked.
   * @returns {Array<Object>} the actions
   */
  function fontActions() {
    return Object.entries(FILE_FONTS).map(([id, [title]]) => ({
      id: `font.${id}`,
      title: `${state.preferences.file_font === id ? '✓ ' : ''}File font: ${title}`,
      run: () => setFileText('file_font', id),
    }));
  }

  // ---------------------------------------------------------------- actions and command palette

  // Every action of the window. The menu bar, the command palette and the slash commands run these same entries.
  // `menu` puts an entry in a menu of the top bar; `slash` makes it a command typed in the message box.
  const ACTIONS = [
    { id: 'edit.save', title: 'Save (⌘S)', menu: 'edit', enabled: () => Boolean(activeTab()), run: () => saveActive() },
    ...[
      ['undo', 'Undo (⌘Z)', 'history'], ['redo', 'Redo (⇧⌘Z)', 'history'],
      ['cut', 'Cut (⌘X)', 'clipboard'], ['copy', 'Copy (⌘C)', 'clipboard'], ['paste', 'Paste (⌘V)', 'clipboard'],
      ['selectAll', 'Select all (⌘A)', 'clipboard'],
      ['find', 'Find and replace (⌘F)', 'text'], ['comment', 'Toggle comment (⌘/)', 'text'],
    ].map(([name, title, group]) => ({
      id: `edit.${name}`, title, group, menu: 'edit', enabled: () => Boolean(activeEditor()), run: () => editCommand(name),
    })),
    { id: 'run.file', title: 'Run file (F5 or ⌃⌥N)', menu: 'run', enabled: () => Boolean(fileToRun()), run: () => runActive(false) },
    { id: 'run.debug', title: 'Debug or continue (⌃F5)', menu: 'run', enabled: () => Boolean(fileToRun()) || state.runDebug, run: () => continueOrRun(true) },
    { id: 'run.stop', title: 'Stop (⇧F5)', menu: 'run', enabled: () => Boolean(state.runTerm), run: () => stopRun() },
    { id: 'run.restart', title: 'Restart (⇧⌘F5)', menu: 'run', enabled: () => Boolean(state.runPath), run: () => restartRun() },
    ...[['pause', 'Pause (F6)'], ['over', 'Step over (F10)'], ['into', 'Step into (F11)'], ['out', 'Step out (⇧F11)']].map(([step, title]) => ({
      id: `run.${step}`, title, group: 'step', menu: 'run', enabled: () => state.runDebug, run: () => debugStep(step),
    })),
    {
      id: 'run.breakpoint', title: 'Toggle breakpoint (F9)', group: 'break', menu: 'run',
      enabled: () => Boolean(activeEditor()) && /\.py$/i.test(activeTab().path), run: () => editCommand('breakpoint'),
    },
    { id: 'chat.new', title: 'New chat', menu: 'file', slash: '/new', meaning: 'start a new chat', run: () => newChat() },
    { id: 'terminal.new', title: 'New terminal', menu: 'file', run: () => newTerminal() },
    { id: 'tabs.closeAll', title: 'Close All Tabs', menu: 'file', enabled: () => groups().some((group) => group.tabs.length), run: () => closeAll() },
    { id: 'folder.open', title: 'Open folder in a new window…', menu: 'file', run: () => openFolder() },
    { id: 'folder.close', title: 'Close folder', menu: 'file', run: () => closeFolder() },
    {
      id: 'chat.compact', title: 'Summarize older messages', slash: '/compact',
      meaning: 'summarize the older messages, so requests are smaller and cheaper', run: () => compactChat(),
    },
    { id: 'settings.model', title: 'Model settings…', menu: 'settings', run: () => openSettings() },
    { id: 'settings.tools', title: 'Tools of the model…', menu: 'settings', run: () => openSettings('tools') },
    { id: 'settings.defaults', title: 'Defaults…', menu: 'settings', run: () => openSettings('defaults') },
    { id: 'file.larger', title: 'Larger file text (⌘+)', menu: 'settings', run: () => resizeFile(1) },
    { id: 'file.smaller', title: 'Smaller file text (⌘−)', menu: 'settings', run: () => resizeFile(-1) },
    { id: 'file.normal', title: 'Normal file text (⌘0)', menu: 'settings', run: () => resizeFile(0) },
    ...[1, 2, 3, 4].map((level) => ({
      id: `level.${level}`, title: `Level of the selected file or folder: ${level}`,
      run: () => { const nodes = selection(); if (nodes.length) chooseLevel(nodes, level); else noteInChat('Select a file or folder first.'); },
    })),
    { id: 'view.explorer', title: 'Explorer', group: 'panels', menu: 'view', run: () => setSidebar('files') },
    { id: 'view.git', title: 'Source control', group: 'panels', menu: 'view', run: () => toggleSidebar('git') },
    { id: 'view.search', title: 'Search', group: 'panels', menu: 'view', run: () => toggleSidebar('search') },
    { id: 'chat.saved', title: 'Saved chats', group: 'panels', menu: 'view', run: () => setSidebar('chats') },
    {
      id: 'chat.sent', title: 'Detail: sent to the model', group: 'sent', menu: 'view',
      run: () => { showView(state.liveView); setChatTab(state.liveView, 'detail'); },
    },
    { id: 'view.flow', title: 'Flow: what the model sees', group: 'sent', menu: 'view', run: async () => failed(await call('open_flow')) },
    { id: 'layout.right', title: 'Split tab to the right', group: 'tab', menu: 'view', run: () => moveActive('right') },
    { id: 'layout.down', title: 'Split tab down', group: 'tab', menu: 'view', run: () => moveActive('down') },
    { id: 'layout.next', title: 'Move tab to the next group', group: 'tab', menu: 'view', run: () => moveActive('next') },
    { id: 'layout.previous', title: 'Move tab to the previous group', group: 'tab', menu: 'view', run: () => moveActive('previous') },
    { id: 'layout.maximize', title: 'Maximize or restore the group (⇧⌘M)', group: 'layout', menu: 'view', run: () => toggleMaximize() },
    { id: 'view.reset', title: 'Reset layout', group: 'layout', menu: 'view', run: () => resetViews() },
    { id: 'help.start', title: 'Get started: classify your files', menu: 'help', run: () => showView('welcome') },
    {
      id: 'help.commands', title: 'Slash commands', menu: 'help', slash: '/help', meaning: 'list the commands',
      run: () => { showView(state.liveView); setChatTab(state.liveView, 'chat'); listCommands(); },
    },
  ];

  /**
   * The entries that show or hide each view, named by its tab and marked when it is on screen.
   * @returns {Array<Object>} the actions
   */
  function viewActions() {
    return Object.entries(VIEWS).map(([id, view]) => ({
      id: `view.${id}`,
      title: `${hasKey(id) ? '✓ ' : ''}${view.title}`,
      run: () => toggleView(id),
    }));
  }

  /**
   * Every action, for the palette.
   * @returns {Array<Object>} the actions
   */
  function allActions() {
    return [...ACTIONS, ...fontActions(), ...viewActions()];
  }

  /**
   * The slash commands and what each one does, read from the actions.
   * @returns {Object} the meaning of each command, by name
   */
  function slashCommands() {
    return Object.fromEntries(ACTIONS.filter((action) => action.slash).map((action) => [action.slash, action.meaning]));
  }

  /**
   * Put the list of the slash commands in the live chat.
   */
  function listCommands() {
    noteInChat(Object.entries(slashCommands()).map(([command, meaning]) => `${command} · ${meaning}`).join('\n'));
  }

  /**
   * Run a command typed in the message box instead of sending it to the model.
   * @param {string} text the command line, starting with `/`
   */
  async function runCommand(text) {
    // the commands are the actions with a slash name; the others get a short note and the list
    const name = text.split(/\s+/)[0].toLowerCase();
    const action = ACTIONS.find((item) => item.slash === name);
    if (action) {
      await action.run();
      return;
    }
    noteInChat(`Unknown command ${name}.`);
    listCommands();
  }

  // the entries of the palette that match what is typed, the one selected, and where the keyboard was before
  let paletteItems = [];
  let paletteIndex = 0;
  let paletteOpener = null;

  /**
   * Open the command palette, empty, with the focus in its field.
   */
  function openPalette() {
    if ($('palette').hidden) paletteOpener = document.activeElement;
    $('palette').hidden = false;
    $('palette-input').value = '';
    paletteIndex = 0;
    renderPalette();
    $('palette-input').focus();
  }

  /**
   * Close the command palette.
   */
  function closePalette() {
    // the keyboard goes back where it was, unless the action moves it
    $('palette').hidden = true;
    if (paletteOpener && paletteOpener.isConnected) paletteOpener.focus();
    paletteOpener = null;
  }

  /**
   * Draw the palette: the actions whose title contains what is typed, the selected one marked.
   */
  function renderPalette() {
    // the list follows the text in the field, and the selection stays in range
    const query = $('palette-input').value.trim().toLowerCase();
    paletteItems = allActions().filter((action) => !query || action.title.toLowerCase().includes(query));
    paletteIndex = Math.min(paletteIndex, Math.max(0, paletteItems.length - 1));
    $('palette-list').replaceChildren(...paletteItems.map((action, index) => h('button', {
      id: `palette-option-${index}`, class: `cmd-item${index === paletteIndex ? ' active' : ''}`, type: 'button',
      role: 'option', 'aria-selected': String(index === paletteIndex), tabindex: '-1',
      on: { mousedown: (event) => { event.preventDefault(); runPalette(action); } },
    }, [h('span', { class: 'cmd-name', text: action.title })])));
    // the field keeps the keyboard and names the selected entry for a screen reader
    const input = $('palette-input');
    if (paletteItems.length) input.setAttribute('aria-activedescendant', `palette-option-${paletteIndex}`);
    else input.removeAttribute('aria-activedescendant');
    $('palette-list').querySelector('.cmd-item.active')?.scrollIntoView({ block: 'nearest' });
  }

  /**
   * Close the palette and run one of its actions.
   * @param {Object} action the action
   */
  function runPalette(action) {
    closePalette();
    action.run();
  }

  /**
   * Keys in the palette field: arrows move, Enter runs the selected action, Escape closes.
   * @param {KeyboardEvent} event the key
   */
  function paletteKey(event) {
    // the palette takes the keys it needs and lets the rest reach the field
    if (event.key === 'Escape') { event.preventDefault(); closePalette(); return; }
    if (event.key === 'Enter' && paletteItems[paletteIndex]) { event.preventDefault(); runPalette(paletteItems[paletteIndex]); return; }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const count = paletteItems.length;
      if (count) paletteIndex = (paletteIndex + (event.key === 'ArrowDown' ? 1 : -1) + count) % count;
      renderPalette();
    }
  }

  // the menus of the top bar: each one lists the actions of its group, and the views in the View menu
  const MENUS = {
    file: () => actionsIn('file'),
    edit: () => actionsIn('edit'),
    run: () => actionsIn('run'),
    view: () => [...actionsIn('view'), { separator: true }, ...viewActions().map(asItem)],
    settings: () => [...actionsIn('settings'), { separator: true }, ...fontActions().map(asItem)],
    help: () => actionsIn('help'),
  };

  /**
   * The menu items of one menu, from the actions.
   * @param {string} menu the menu name
   * @returns {Array<Object>} the items, with a label and a run
   */
  function actionsIn(menu) {
    const actions = ACTIONS.filter((action) => action.menu === menu);
    return actions.flatMap((action, index) => (
      index && action.group !== actions[index - 1].group ? [{ separator: true }, asItem(action)] : [asItem(action)]));
  }

  /**
   * An action as an entry of a menu.
   * @param {Object} action the action
   * @returns {Object} the item, with a label and a run
   */
  function asItem(action) {
    return { label: action.title, run: action.run, disabled: Boolean(action.enabled) && !action.enabled() };
  }

  /**
   * Open a menu of the top bar below its button; a second click on the same button closes it.
   * @param {HTMLElement} button the menu button
   * @param {string} name the menu, a key of MENUS
   */
  function openMenu(button, name) {
    // only one menu is open at a time
    const wasOpen = button.getAttribute('aria-expanded') === 'true';
    closeMenu();
    if (wasOpen) return;
    button.setAttribute('aria-expanded', 'true');
    const items = MENUS[name]().map((item) => (item.separator
      ? h('div', { class: 'ctx-sep', role: 'separator' })
      : h('button', {
        class: 'ctx-item', role: 'menuitem', title: item.note || '',
        disabled: item.disabled ? 'disabled' : null,
        on: { click: () => { closeMenu(); item.run(); } },
      }, [item.label])));
    // the menu opens under its button; Escape closes it and gives the keyboard back to the button
    showFloatingMenu(items, { below: button.getBoundingClientRect() }, {
      onEscape: () => { button.setAttribute('aria-expanded', 'false'); button.focus(); },
    });
  }

  // ---------------------------------------------------------------- edit and run

  // the files the Run menu can start
  const RUNNABLE = /\.(py|sh|js|mjs)$/i;

  /**
   * The editor of the file with the keyboard, when its text is on screen.
   * @returns {Object|null} the editor, or null in a view, a table, a preview or the model's view
   */
  function activeEditor() {
    const tab = activeTab();
    const frame = tab && frames.get(focusedNode().id);
    return frame && frame.editorEl.offsetParent ? frame.editor : null;
  }

  /**
   * Run an editing command on the file shown.
   * @param {string} name the command
   */
  async function editCommand(name) {
    const editor = activeEditor();
    if (editor && !(await editor.command(name))) failed({ error: 'The menu cannot read the clipboard here. Press ⌘V.' });
  }

  /**
   * The file the Run menu starts: the one with the keyboard or, from a terminal or the chat, the last one that ran.
   * @returns {string|null} its path, or null when it is not a script of a known type
   */
  function fileToRun() {
    const tab = activeTab();
    const path = tab ? tab.path : state.runPath;
    return path && RUNNABLE.test(path) ? path : null;
  }

  /**
   * Save a file and run it in the terminal named Run, which is the user's own shell, outside the sandbox.
   * @param {boolean} debug true to run it under the debugger
   * @param {string|null} path the file
   */
  async function runActive(debug, path = fileToRun()) {
    if (!path) { failed({ error: 'Open a .py, .sh or .js file first.' }); return; }

    // what runs is what is on the disk
    const tab = state.tabs.find((open) => open.path === path);
    if (tab && tab.text !== tab.saved) await saveActive(tab);
    if (tab && tab.text !== tab.saved) return;

    // one terminal is kept for the runs, so a command never lands in a program of another terminal
    if (!state.terms.has(state.runTerm)) {
      state.runTerm = startTerminal();
      state.terms.get(state.runTerm).name = 'Run';
    }
    const id = state.runTerm;
    activateTerminal(id);
    showView('terminal');
    await openTerminal(id);
    const result = await call('run_file', path, id, debug, debug ? breakpoints() : {});
    if (failed(result)) return;
    state.runDebug = debug;
    state.runPath = path;
    state.termTyped = true;
    state.terms.get(id).term.focus();
  }

  /**
   * Continue the debugger when it is running, else start the active file.
   * @param {boolean} debug true to start it under the debugger
   */
  async function continueOrRun(debug) {
    if (state.runDebug && !(await call('debug_step', 'continue', state.runTerm)).error) return;
    state.runDebug = false;
    await runActive(debug);
  }

  /**
   * Advance the debugger by one step.
   * @param {string} step `over`, `into`, `out` or `pause`
   */
  async function debugStep(step) {
    if (state.runDebug) failed(await call('debug_step', step, state.runTerm));
  }

  /**
   * Stop the program started from the Run menu, keeping its terminal.
   */
  async function stopRun() {
    if (!state.terms.has(state.runTerm)) return;
    failed(await call('stop_run', state.runTerm, state.runDebug));
    state.runDebug = false;
  }

  /**
   * Stop the file that last ran and start it again in the same way, with or without the debugger.
   */
  async function restartRun() {
    const { runPath, runDebug } = state;
    if (!runPath) return;
    await stopRun();
    await runActive(runDebug, runPath);
  }

  /**
   * The keys of the Run menu, the same as in VSCode, but F5 alone runs and Ctrl+F5 debugs. Ctrl+Alt+N runs too: macOS
   * may keep the function keys for itself.
   * @param {KeyboardEvent} event the key
   */
  function runKey(event) {
    const command = event.ctrlKey || event.metaKey;
    const name = event.ctrlKey && event.altKey && event.code === 'KeyN' ? 'run' : event.key;
    const action = {
      run: () => runActive(false),
      F5: () => {
        if (event.shiftKey) return command ? restartRun() : stopRun();
        return continueOrRun(command);
      },
      F6: () => debugStep('pause'),
      F9: () => editCommand('breakpoint'),
      F10: () => debugStep('over'),
      F11: () => debugStep(event.shiftKey ? 'out' : 'into'),
    }[name];
    // a program in a terminal keeps its function keys, but in the Run terminal the debugger comes first, and F5
    // and the Run key always belong to the menu: the keyboard is there after a run, and the next key may be Stop or Restart
    const inRun = state.activeTerm === state.runTerm && (state.runDebug || ['F5', 'run'].includes(name));
    if (!action || (event.target.closest?.('.xterm') && !inRun)) return;
    event.preventDefault();
    event.stopPropagation();
    action();
  }

  // ---------------------------------------------------------------- terminals

  /**
   * Start the shell of a terminal view, or resize it when it runs. The shell is the user's own, on this computer:
   * it is not sandboxed and nothing it prints is ever sent to the model.
   * @param {string} id the terminal view
   */
  async function openTerminal(id) {
    const entry = state.terms.get(id);
    if (!entry) return;

    // the panel and the Run menu may ask at the same moment: one call starts the shell
    entry.opening = entry.opening || startShell(id, entry).finally(() => { entry.opening = null; });
    await entry.opening;
  }

  /**
   * Ask for the shell of a terminal.
   * @param {string} id the terminal view
   * @param {Object} entry its record
   */
  async function startShell(id, entry) {
    // the shell gets the size of its panel
    entry.term.fit();
    const { cols, rows } = entry.term.size();
    const opened = await call('term_open', cols, rows, id);
    if (opened.error) entry.term.write(`\r\n${opened.error}\r\n`);
    else {
      entry.opened = true;
      entry.alive = opened.alive;
    }
  }

  /**
   * Send the keys the user types to the shell of a terminal; Enter on a finished shell starts a new one.
   * @param {string} id the terminal view
   * @param {string} data the keys
   */
  async function typeInTerminal(id, data) {
    // a finished shell comes back on Enter
    const entry = state.terms.get(id);
    if (!entry) return;
    if (!entry.alive) {
      if (data === '\r') await openTerminal(id);
      return;
    }
    if (data.includes('\r')) state.termTyped = true;

    // the keys go one call at a time: the bridge runs each call in its own thread, and two calls in flight can arrive
    // in the wrong order, which scrambles what is typed
    entry.writes = (entry.writes || Promise.resolve()).then(async () => {
      const result = await call('term_write', data, id);
      if (result.error) entry.alive = false;
    });
    await entry.writes;
  }

  /**
   * Draw what each shell prints, polling fast while it talks and slowly when it is quiet. After a command, once the
   * output of all the terminals settles, the tree and the clean tabs are reloaded, because the command may have
   * changed files.
   */
  async function termLoop() {
    // for the life of the folder: each opened terminal is read in turn
    let quietSince = Date.now();
    while (!state.closing) {
      for (const [id, entry] of [...state.terms]) {
        if (!entry.opened) continue;
        const result = await call('term_read', id);
        const now = Date.now();
        if (!result.error) {
          if (result.data) {
            entry.term.write(result.data);
            quietSince = now;
          }
          if (entry.alive && !result.alive) {
            entry.term.write('\r\n\x1b[2m[the shell exited · press Enter to start a new one]\x1b[0m\r\n');
          }
          entry.alive = result.alive;
        }
      }
      const now = Date.now();
      if (state.termTyped && now - quietSince > TERM_SETTLE_MILLISECONDS) {
        state.termTyped = false;
        await loadTree();
        await reloadCleanTabs();
      }
      const wait = now - quietSince < TERM_IDLE_MILLISECONDS ? TERM_POLL_MILLISECONDS : TERM_IDLE_MILLISECONDS;
      await new Promise((resolve) => setTimeout(resolve, wait));
    }
  }

  /**
   * Whether a view is on screen: it is on the page, and it is the tab its group shows.
   * @param {string} id the view
   * @returns {boolean} true when it is visible now
   */
  function isShownView(id) {
    const group = groupOf(id);
    return Boolean(group) && group.active === id;
  }

  // All the terminals are one panel, the view `terminal`. Each terminal keeps its own shell and its own xterm; the panel
  // shows the active one, and a list at its right names all of them.

  /**
   * Register a terminal: its xterm and its shell, which starts when the terminal is shown in the panel. Its pane waits
   * in the store until it is the active one, and it is listed at the right of the panel.
   * @param {string} id the terminal id
   */
  function addTerminal(id) {
    // the pane holds the xterm; its keys and size go to the shell of this terminal only
    const pane = $('terminal-template').content.firstElementChild.cloneNode(true);
    pane.id = `term-pane-${id}`;
    $('view-store').append(pane);
    const term = createTerminal(
      pane.querySelector('.term'),
      (data) => typeInTerminal(id, data),
      (cols, rows) => { if (state.terms.get(id)?.alive) call('term_resize', cols, rows, id); },
    );
    // two short lines, so a narrow terminal does not cut a word in half
    term.write('[90mLocal shell, outside the sandbox.\r\nWhat you type here is never sent to the model.\x1b[0m\r\n');

    // the first terminal is plain `Terminal`; the others are numbered by their id, which only grows
    const number = id.startsWith('terminal-') ? Number(id.slice('terminal-'.length)) : 1;
    state.terms.set(id, { term, host: pane, name: number === 1 ? 'Terminal' : `Terminal ${number}`, alive: false, opened: false });
    renderTermList();
  }

  /**
   * Start a new terminal and make it the active one. It is not shown until the panel is.
   * @returns {string} its id
   */
  function startTerminal() {
    // the number only grows, so a closed terminal's id is never reused
    const id = `terminal-${++state.terminalCount}`;
    addTerminal(id);
    activateTerminal(id);
    return id;
  }

  /**
   * Open a new terminal in the panel, and show the panel.
   */
  function newTerminal() {
    startTerminal();
    state.focusTerminal = true;
    showView('terminal');
  }

  /**
   * Show a terminal in the panel: its pane takes the place of the one shown, and the list marks it. In a panel that is on
   * screen, the terminal is fitted to it at once.
   * @param {string} id the terminal id
   */
  function activateTerminal(id) {
    const entry = state.terms.get(id);
    if (!entry) return;
    state.activeTerm = id;
    $('term-host').replaceChildren(entry.host);
    $('term-empty').hidden = true;
    renderTermList();
    if (isShownView('terminal')) focusActiveTerminal();
  }

  /**
   * Fit the active terminal to the panel, and give it the keyboard when asked. Its shell starts the first time it is
   * shown. The terminal does not take the keyboard by itself: it traps the Tab key, and a person who just opened the
   * window would type into a shell.
   * @param {boolean} focus true to give the terminal the keyboard
   */
  function focusActiveTerminal(focus = true) {
    // the shell gets the size of the panel; the first showing starts it
    const id = state.activeTerm;
    const entry = state.terms.get(id);
    if (!entry) return;
    entry.term.fit();
    if (focus) entry.term.focus();
    if (!entry.opened) openTerminal(id);
  }

  /**
   * Draw the list of the terminals at the right of the panel: one row per shell, the active one marked, and a button on
   * each row that ends its shell.
   */
  function renderTermList() {
    const rows = [...state.terms].map(([id, entry]) => {
      const active = id === state.activeTerm;
      return pressable(h('li', {
        class: `term-item${active ? ' active' : ''}`, role: 'option', 'aria-selected': String(active),
        on: { click: () => activateTerminal(id) },
      }, [
        h('span', { class: 'term-name', text: entry.name }),
        h('button', {
          class: 'icon-btn term-kill', type: 'button', 'data-icon': 'close', 'aria-label': `Close ${entry.name}`,
          title: 'Close this terminal (its shell stops)',
          on: { click: (event) => { event.stopPropagation(); closeTerminal(id); } },
        }),
      ]));
    });
    $('term-list').replaceChildren(...rows);
    drawIcons($('term-list'));
  }

  /**
   * Close a terminal: its shell is hung up, and it leaves the list. A running shell asks first. When it was the active
   * one, the last terminal left takes its place; with none left, the panel says so.
   * @param {string} id the terminal id
   */
  async function closeTerminal(id) {
    // the shell of a terminal that is running ends with it, so the user is asked first
    const entry = state.terms.get(id);
    if (!entry) return;
    if (entry.alive && !(await askDialog('Close this terminal?', { text: 'Its shell stops.', ok: 'Close terminal', danger: true }))) return;
    await call('term_close', id);
    state.terms.delete(id);
    entry.host.remove();
    if (state.activeTerm !== id) {
      renderTermList();
      return;
    }
    const next = [...state.terms.keys()].pop();
    if (next) {
      activateTerminal(next);
      return;
    }
    state.activeTerm = null;
    $('term-host').replaceChildren();
    $('term-empty').hidden = false;
    renderTermList();
  }

  /**
   * Show the panel, or take it off the page when it is shown. With no terminal open, it opens a new one.
   */
  function toggleTerminal() {
    if (!state.terms.size) newTerminal();
    else if (hasKey('terminal')) hideView('terminal');
    else {
      state.focusTerminal = true;
      showView('terminal');
    }
  }

  // ---------------------------------------------------------------- runs

  /**
   * Draw the list of the runs of the agent.
   */
  async function refreshRuns() {
    // masked commands and the status of each run
    const runs = await call('model_runs');
    const pane = $('runs-pane');
    clear(pane);
    if (runs.error) {
      pane.append(h('div', { class: 'empty-note', role: 'alert', text: `The runs could not be read: ${runs.error}` }));
      return;
    }
    if (!runs.length) pane.append(h('div', { class: 'empty-note', text: 'The agent has not run anything yet.' }));
    for (const run of runs) {
      pane.append(h('div', { class: 'run' }, [
        h('span', { class: `kind ${run.kind}`, text: run.kind }),
        h('span', { class: 'cmd', text: run.cmd }),
        h('span', { class: 'note', text: [run.status === 'running' ? 'running' : '', run.note].filter(Boolean).join(' · ') }),
      ]));
    }
  }

  // ---------------------------------------------------------------- chat view

  // Every chat is a tab with one chat in it; the first one is the chat view. Each chat has two tabs of its own: the
  // conversation, and the detail of what left the computer. The saved chats are in the left panel. One chat is live:
  // the model writes in it, and the composer and the detail move into it. The live chat is the one shown last.

  /**
   * Show one tab of a chat. A chat that is not live becomes live, since the detail and the composer belong to the live
   * chat; the sent messages are read again when the detail is shown.
   * @param {string} id the chat
   * @param {string} name `chat` or `detail`
   */
  function setChatTab(id, name) {
    const view = state.chatViews.get(id);
    if (!view) return;
    view.tab = name;
    for (const button of view.pane.querySelectorAll('.chat-bar .sub-tab')) {
      const on = button.dataset.sub === name;
      button.classList.toggle('active', on);
      button.setAttribute('aria-selected', String(on));
      button.tabIndex = on ? 0 : -1;
    }
    view.pane.querySelector('.chat-talk').hidden = name !== 'chat';
    view.pane.querySelector('.chat-detail').hidden = name !== 'detail';
    if (state.liveView !== id) activateChat(id);
    if (name === 'detail') refreshSent();
  }

  /**
   * Show the end of every conversation, and of what was sent, inside an element. The browser forgets how far a part
   * was scrolled when it is moved or hidden, and would show its start again.
   * @param {ParentNode} el where to look
   */
  function showLatest(el) {
    for (const part of el.querySelectorAll('.chat-log, #sent-lanes')) part.scrollTop = part.scrollHeight;
  }

  // a part that comes back in sight had no height while it was hidden
  const hiddenParts = new WeakSet();
  const returning = new ResizeObserver((entries) => {
    for (const { target } of entries) {
      if (!target.clientHeight) hiddenParts.add(target);
      else if (hiddenParts.delete(target)) target.scrollTop = target.scrollHeight;
    }
  });

  /**
   * Make the pane of one chat: a clone of the chat template, empty and not yet on the page.
   * @param {string} id the chat id in the window
   * @returns {Object} the chat: its pane, its log and the saved id, which is set once the chat has one
   */
  function makeChatPane(id) {
    // one pane is one chat: it has its own log, and the window keeps the pane under the id of its tab
    const pane = $('chat-template').content.firstElementChild.cloneNode(true);
    drawIcons(pane);
    pane.dataset.chat = id;
    const view = { chatId: null, pane, log: pane.querySelector('.chat-log'), tab: 'chat' };
    state.chatViews.set(id, view);
    returning.observe(view.log);

    // each tab names the part it shows, so a screen reader can tell the two apart
    for (const button of pane.querySelectorAll('.chat-bar .sub-tab')) {
      const part = pane.querySelector(button.dataset.sub === 'chat' ? '.chat-talk' : '.chat-detail');
      button.id = `${id}-tab-${button.dataset.sub}`;
      part.id = `${id}-part-${button.dataset.sub}`;
      button.setAttribute('aria-controls', part.id);
      part.setAttribute('aria-labelledby', button.id);
      button.addEventListener('click', () => setChatTab(id, button.dataset.sub));
    }
    pane.querySelector('.chat-bar').addEventListener('keydown', subTabKey);
    pane.querySelector('.new-chat').addEventListener('click', newChat);
    drawLevelCounts(pane.querySelector('.level-counts'));
    return view;
  }

  /**
   * Add a chat tab: a chat of its own, in a pane that waits in the store until a group shows it. Showing the tab makes
   * its chat the live one, the same way a terminal starts its shell when it is shown.
   * @param {string} id the chat id in the window
   * @param {string} title the name of its tab
   * @returns {Object} the chat
   */
  function addChatTab(id, title) {
    const view = makeChatPane(id);
    $('view-store').append(view.pane);
    VIEWS[id] = {
      title,
      el: view.pane,
      onShow: () => activateChat(id),
      onClose: () => closeChat(id),
    };
    return view;
  }

  /**
   * The log where the live chat draws.
   * @returns {HTMLElement} the log
   */
  function liveLog() {
    return state.chatViews.get(state.liveView).log;
  }

  /**
   * Put a note in the live chat, in the same style as the notes of the commands.
   * @param {string} text the note
   */
  function noteInChat(text) {
    addChat(h('div', { class: 'assistant-text dim', text }));
  }

  /**
   * Make a chat the live one: the model writes in its chat from now on, and the composer follows it.
   * @param {string} id the chat
   */
  function setLive(id) {
    // the steps of the old answer belong to the old chat; the new live chat starts without them
    state.liveView = id;
    state.steps = null;
    state.toolCards.clear();
    placeComposer(id);
  }

  /**
   * Put the message box and the detail of what was sent in the pane of the live chat. Without this a new chat would
   * have no box to write in.
   * @param {string} id the live chat
   */
  function placeComposer(id) {
    const pane = state.chatViews.get(id)?.pane;
    if (!pane) return;
    pane.querySelector('.chat-composer').append($('dock-footer'));
    pane.querySelector('.chat-detail').append($('sent-pane'));
  }

  /**
   * Close the tab of a chat. The chat stays saved. The live chat cannot be closed while the model works; when it is
   * closed, another chat becomes the live one, or a new chat starts when there is none.
   * @param {string} id the chat
   */
  async function closeChat(id) {
    if (!state.chatViews.has(id)) return;
    if (state.liveView === id) {
      if (state.busy) {
        noteInChat('The model is still working: close the chat when it has finished.');
        return;
      }
      // the window switches to the other chat first, so the composer never writes to a chat that is gone
      const other = [...state.chatViews.keys()].find((key) => key !== id);
      if (other) {
        await activateChat(other);
        showView(other);
      } else await newChat();
      if (state.liveView === id) return;
    }
    state.chatViews.delete(id);
    removeView(id);
  }

  /**
   * Give the live chat the id the window saved it under, once its first message is sent.
   */
  async function rememberLiveChat() {
    // the id exists only after the first message, so the pane learns it then
    const live = await call('live_chat');
    const view = state.chatViews.get(state.liveView);
    if (view && live.id) view.chatId = live.id;
  }

  /**
   * Make a chat the live one. The window switches the model's chat to it, and the chat it leaves stays saved. A turn
   * that is running keeps its chat: it is refused until the model is done.
   * @param {string} id the chat
   */
  async function activateChat(id) {
    // only a chat that is not live can be made live
    const view = state.chatViews.get(id);
    if (!view || state.liveView === id) return;
    if (state.busy) {
      noteInChat('The model is still working: switch chats when it has finished.');
      return;
    }
    if (!view.chatId) {
      // an empty chat has nothing saved: the window starts a new chat for it, and a chat with text is never empty
      if (view.log.childElementCount) return;
      if (failed(await call('new_chat'))) return;
    } else {
      const opened = await call('open_chat', view.chatId);
      if (failed(opened)) return;
    }
    setLive(id);
  }

  /**
   * Start an empty chat in a new tab, shown in the group with the keyboard. The chat it leaves stays saved.
   */
  async function newChat() {
    // refused while the model works
    if (failed(await call('new_chat'))) return;
    const id = `chat-${++state.chatCount}`;
    addChatTab(id, `Chat ${state.chatCount}`);
    setLive(id);
    showContext({});
    showView(id);
    $('prompt').focus();
  }

  /**
   * Show a saved chat in a tab of its own, or in the tab it already has. The saved chat becomes the live one.
   * @param {string} id the chat
   * @param {string} title its title, for the tab
   */
  async function openChat(id, title = 'Chat') {
    // a chat that has a tab is shown there
    const shown = [...state.chatViews].find(([, view]) => view.chatId === id);
    if (shown) {
      showView(shown[0]);
      return;
    }

    // the window switches to the chat first, so a refusal changes nothing on screen
    const opened = await call('open_chat', id);
    if (failed(opened)) return;
    const paneId = `chat-${++state.chatCount}`;
    const view = addChatTab(paneId, title);
    view.chatId = id;
    setLive(paneId);

    // the saved events are drawn as they were drawn live
    state.replaying = true;
    for (const event of opened.events) handleEvent(event);
    state.replaying = false;
    showView(paneId);
    liveLog().scrollTop = liveLog().scrollHeight;
  }

  /**
   * Empty the live chat's log.
   */
  function clearChat() {
    // the cards of the old chat are gone, and so are the notes the tool events would update
    clear(liveLog());
    meter.cost = 0;
    showContext({});
    state.toolCards.clear();
  }

  /**
   * Compact the older messages of the live chat, and say what happened in the chat.
   */
  async function compactChat() {
    noteInChat('Summarizing the older messages…');
    setBusy(true);
    const result = await call('compact_chat');
    setBusy(false);
    if (failed(result)) return;
    if (!result.summarized) noteInChat('The conversation is still short: nothing to summarize.');
  }

  /**
   * Ask for a folder with the system dialog, and open it in a new window of the app.
   */
  async function openFolder() {
    // the current window stays open; unsaved text stays where it is
    const picked = await call('pick_folder');
    if (failed(picked) || !picked.path) return;
    failed(await call('open_folder', picked.path));
  }

  /**
   * Close the current folder and go to the start screen, asking first when some file has unsaved text.
   */
  async function closeFolder() {
    // unsaved text is not lost silently, as when a single tab is closed
    const unsaved = state.tabs.filter((tab) => tab.text !== tab.saved);
    if (unsaved.length && !(await askDialog(`Close this folder with ${unsaved.length} unsaved file(s)?`, {
      text: 'The unsaved changes are lost.', ok: 'Close folder', danger: true,
    }))) return;
    if (state.busy) {
      failed({ error: 'the model is working: press Stop first' });
      return;
    }
    // the polling loops stop first, so no answer comes back after the page is replaced
    state.closing = true;
    await new Promise((resolve) => setTimeout(resolve, CLOSE_SETTLE_MILLISECONDS));
    const result = await call('close_folder');
    if (failed(result)) {
      // the folder stays open, so the loops start again
      state.closing = false;
      pollAnalysis();
      termLoop();
    }
  }

  // ---------------------------------------------------------------- splitters

  /**
   * Set the width of the explorer and keep it within its bounds.
   * @param {string} id the id of the splitter
   * @param {number} size the size wanted, in pixels
   */
  function setPaneSize(id, size) {
    // clamp, apply through the CSS variable, and remember
    const sash = SASHES[id];
    sash.current = Math.round(Math.min(sash.max, Math.max(sash.min, size)));
    document.documentElement.style.setProperty(sash.variable, `${sash.current}px`);
  }

  /**
   * Save the width of the explorer, so the next start opens the same layout.
   */
  function saveLayout() {
    // a missing or full storage is not worth an error
    const sizes = {};
    for (const [id, sash] of Object.entries(SASHES)) if (sash.current) sizes[id] = sash.current;
    try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(sizes)); } catch (error) { /* keep the layout in memory */ }
  }

  /**
   * Fold or unfold the data level panel, and remember the choice.
   */
  function wireLevelPanel() {
    // the same chevron as the folders of the tree, then the choice of the last session, if any
    const toggle = $('level-toggle');
    toggle.querySelector('.chev').append(icon('chevron', 16));
    const show = (open) => {
      toggle.setAttribute('aria-expanded', String(open));
      $('level-setter').classList.toggle('folded', !open);
    };
    let folded = false;
    try { folded = localStorage.getItem(LEVEL_FOLDED_KEY) === '1'; } catch (error) { /* start unfolded */ }
    show(!folded);
    toggle.addEventListener('click', () => {
      const open = toggle.getAttribute('aria-expanded') !== 'true';
      show(open);
      try { localStorage.setItem(LEVEL_FOLDED_KEY, open ? '0' : '1'); } catch (error) { /* keep it in memory */ }
    });
  }

  /**
   * Make the explorer's splitter draggable and restore its saved width. The splitters between the groups are made by
   * `splitter`.
   */
  function wireSashes() {
    // the width of the last session, if any
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || '{}') || {}; } catch (error) { saved = {}; }
    for (const [id, sash] of Object.entries(SASHES)) {
      if (Number.isFinite(saved[id])) setPaneSize(id, saved[id]);

      // drag: the explorer follows the pointer from where the drag started
      const element = $(id);
      element.addEventListener('pointerdown', (event) => {
        event.preventDefault();
        // capture keeps the drag going when the pointer leaves the thin splitter
        try { element.setPointerCapture(event.pointerId); } catch (error) { /* a synthetic pointer */ }
        const start = event.clientX;
        const box = $('explorer').getBoundingClientRect();
        const from = box.width;
        element.classList.add('dragging');
        document.body.classList.add('resizing', 'v');
        const move = (moved) => setPaneSize(id, from + sash.sign * (moved.clientX - start));
        const stop = () => {
          element.removeEventListener('pointermove', move);
          element.removeEventListener('pointerup', stop);
          element.removeEventListener('pointercancel', stop);
          element.classList.remove('dragging');
          document.body.classList.remove('resizing', 'v');
          saveLayout();
        };
        element.addEventListener('pointermove', move);
        element.addEventListener('pointerup', stop);
        element.addEventListener('pointercancel', stop);
      });

      // double click: back to the default width
      element.addEventListener('dblclick', () => {
        setPaneSize(id, sash.size);
        saveLayout();
      });
    }
  }

  // ---------------------------------------------------------------- chat

  /**
   * Add a node to the chat and scroll to it, if the chat was already at the bottom.
   * @param {HTMLElement} node the node
   * @param {boolean} force scroll even if the user scrolled up (their own message)
   */
  function addChat(node, force = false) {
    // follow the conversation, unless the user scrolled up to read something
    const log = liveLog();
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < STICK_PIXELS;
    log.append(node);
    if (atBottom || force) log.scrollTop = log.scrollHeight;
  }

  /**
   * Add a technical step (a tool call) to the block of steps of the current answer, which is closed at the end.
   * @param {HTMLElement} node the card of the tool call
   */
  function addStep(node) {
    // one block per answer; follow the chat down if it was at the bottom
    const log = liveLog();
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < STICK_PIXELS;
    if (!state.steps) {
      state.steps = h('details', { class: 'steps', open: '' }, [h('summary', { text: 'Working…' })]);
      state.stepCount = 0;
      log.append(state.steps);
    }
    state.steps.append(node);
    state.stepCount += 1;
    state.steps.firstChild.textContent = `${state.stepCount} ${state.stepCount === 1 ? 'step' : 'steps'}`;
    if (atBottom) log.scrollTop = log.scrollHeight;
  }

  /**
   * Fold the steps of the answer that just ended: the details stay one click away.
   */
  function closeSteps() {
    // nothing to do when the answer used no tool
    if (state.steps) state.steps.open = false;
    state.steps = null;
  }

  /**
   * Build a card that shows an error.
   * @param {string} text the message
   * @returns {HTMLElement} the card
   */
  function errorCard(text) {
    return h('div', { class: 'card error' }, [h('pre', { text })]);
  }

  /**
   * The card of a turn that failed: the sentence that says what happened and what to do, and a button that sends the
   * same message again. The failed turn left nothing in the conversation, so sending it again cannot repeat it.
   * @param {string} text the sentence of Python
   * @returns {HTMLElement} the card
   */
  function turnErrorCard(text) {
    const retry = h('button', { type: 'button', class: 'ghost-btn', text: 'Try again' });
    // the card goes away when the message is sent again, so the button needs no state of its own
    retry.addEventListener('click', resendLast);
    // a sentence about the key leads to where the key is set
    const settings = h('button', { type: 'button', class: 'ghost-btn', text: 'Open settings', on: { click: openSettings } });
    return h('div', { class: 'card error', role: 'alert' }, [
      h('p', { class: 'error-text', text }),
      /API key/.test(text) ? settings : '',
      state.lastMessage ? retry : '',
    ]);
  }

  /**
   * Build the card of a tool call of the agent.
   * @param {Object} event the `tool` event, with the masked summary
   * @returns {HTMLElement} the card
   */
  function toolCard(event) {
    // a script is shown in full by its question, so here it is named, not quoted
    const cmd = event.kind === 'python' ? 'script' : event.cmd;
    const note = h('div', { class: 'tool-note', text: event.note || '' });
    state.toolCards.set(event.id, note);
    return h('div', { class: 'tool-card' }, [
      h('div', {}, [h('span', { class: `tool-name ${event.kind}`, text: event.kind }), ` ${cmd}`]),
      note,
    ]);
  }

  /**
   * Build the button that puts a file back as it was before the model changed it.
   * @param {number} change the number of the saved copy
   * @returns {HTMLElement} the button
   */
  function undoButton(change) {
    const button = h('button', { class: 'link-btn undo-btn', type: 'button', text: 'Undo', title: 'Put things back as they were before this change' });
    button.addEventListener('click', async () => {
      const result = await call('undo_change', change);
      if (failed(result)) return;
      button.replaceWith(h('span', { class: 'tool-undone', text: `undone: ${result.path}` }));
      await loadTree();
      await reloadCleanTabs();
    });
    return button;
  }

  /**
   * Build the card that asks the user to allow a change or a command. The text is real and stays on this computer.
   * @param {Object} event the `confirm` event
   * @returns {HTMLElement} the card
   */
  function confirmCard(event) {
    // the preview is a diff or code: color the added and removed lines
    const preview = h('pre', {});
    for (const line of event.preview.split('\n')) {
      const kind = line.startsWith('+') && !line.startsWith('+++') ? 'add' : line.startsWith('-') && !line.startsWith('---') ? 'del' : '';
      preview.append(h('div', { class: kind, text: line || ' ' }));
    }
    // the questions with words of their own; only the output of code can be allowed for the whole session
    const isCode = ['bash', 'python'].includes(event.path);
    // a tool with internet is never allowed as a group: only one command of it can be, by name
    const isTool = event.action === 'tool';
    const own = {
      continue: {
        title: 'Continue?', yes: 'Continue', no: 'Answer now', denied: 'The model will answer now.',
        note: 'Stopping makes the model answer with what it has.',
      },
      unmasked: {
        title: 'Send without finding names?', yes: 'Send anyway', no: 'Do not send', denied: 'Nothing was sent.',
        note: 'Names, places and organizations would leave in clear, for this whole chat.',
      },
      output: {
        title: isCode ? 'Send this output to the model?' : `Send ${event.path} to the model?`, yes: 'Send', no: 'Keep it here', group: 'code output',
        denied: 'Kept on this computer. The model was told.',
        note: 'The names and codes that Ombria finds are replaced. In encoded or altered text it finds none: do not send text you cannot read.',
      },
    }[event.action];
    const notes = {
      tool: 'Your tool runs outside the sandbox, with internet and the real values. What it prints is masked for the model.'
        + (event.can_remember ? ' “Always allow” covers this command with any values, also in later chats. Undo it in Settings → Tools.' : ''),
      run: 'Runs on this computer. You are asked before what it prints goes to the model, when it can read masked files.',
    };
    const titles = {
      tool: 'Run your tool, with internet?',
      run: event.path === 'python' ? 'Run this Python script?' : 'Run this command?',
      trash: `Move ${event.path} to the Trash?`,
      git: event.path === 'pull' ? 'Pull from the remote?' : 'Commit these changes?',
    };
    const note = h('span', { class: 'note', text: own?.note || notes[event.action] || 'Real values go to disk, not to the model.' });
    const foot = h('div', { class: 'card-foot' });

    // answering locks the card; a question the window no longer waits for (timed out, or the turn was stopped)
    // says that nothing was allowed
    const expire = () => {
      state.openQuestions.delete(expire);
      foot.replaceChildren(note);
      note.textContent = 'No longer waiting for an answer: nothing was allowed.';
    };
    state.openQuestions.add(expire);
    const answer = async (allow, remember = false) => {
      state.openQuestions.delete(expire);
      foot.replaceChildren(note);
      note.textContent = allow ? (remember ? (isTool ? 'Allowed, and from now on without asking. Undo it in Settings → Tools.' : 'Allowed for this session.') : 'Allowed.') : (own?.denied || 'Denied. The model was told.');
      const result = await call('answer_confirm', event.id, allow, remember);
      if (result.error) expire();
      refreshAuto();
    };
    const group = isTool ? null : own ? own.group : event.action === 'run' ? 'code' : event.action === 'git' ? 'git actions' : event.action === 'trash' ? 'deletions' : 'file changes';
    foot.append(
      h('button', { class: 'primary-btn', type: 'button', text: own?.yes || 'Allow', on: { click: () => answer(true) } }),
      ...(event.can_remember ? [h('button', { class: 'ghost-btn', type: 'button', text: `Always allow ${event.path}`, on: { click: () => answer(true, true) } })] : []),
      ...(!group ? [] : [h('button', { class: 'ghost-btn', type: 'button', text: `Allow all ${group} this session`, on: { click: () => answer(true, true) } })]),
      h('button', { class: 'ghost-btn', type: 'button', text: own?.no || 'Deny', on: { click: () => answer(false) } }),
      note,
    );
    return h('div', { class: 'card' }, [
      h('div', { class: 'card-head' }, [
        h('span', { class: 'title', text: own?.title || titles[event.action] || `${event.action[0].toUpperCase()}${event.action.slice(1)} ${event.path}?` }),
        h('span', { class: 'tag', text: 'shown only to you' }),
      ]),
      preview,
      foot,
    ]);
  }

  // what a finish reason means, in words
  const FINISH_WORDS = {
    stop: 'stop (finished normally)', length: 'length (cut: the output limit was reached)',
    tool_calls: 'tool calls (it asked to run a tool)', content_filter: 'content filter (blocked by the provider)',
  };

  /**
   * The tooltip of an answer: who answered, with which model, how long it took, the tokens, the speed and the cost.
   * Only what the provider reported is listed.
   * @param {Object} meta the stats of the answer
   * @returns {string} the tip
   */
  /**
   * Write an amount of dollars with the digits that matter for its size.
   * @param {?number} amount what the provider charged, or nothing when it did not say
   * @returns {string} such as `$0.00042`, or an empty text without an amount
   */
  function money(amount) {
    // small amounts need more digits; no amount, no text
    if (!amount) return '';
    return `$${Number(amount).toFixed(amount < 0.01 ? 5 : 4)}`;
  }

  function metricsTip(meta) {
    const number = (value) => Number(value).toLocaleString('en-US');
    const input = meta.prompt_tokens;
    const output = meta.completion_tokens;
    const total = input || output ? (input || 0) + (output || 0) : 0;
    const rows = [
      ['Provider', meta.provider], ['Model', meta.model || state.model],
      ['Time', meta.seconds ? `${meta.seconds} s` : ''],
      ['Input', input ? `${number(input)} tokens` : ''], ['Output', output ? `${number(output)} tokens` : ''],
      ['Total', total ? `${number(total)} tokens` : ''],
      ['Speed', output && meta.seconds ? `${Math.round(output / meta.seconds)} tokens/s` : ''],
      ['Finish', meta.finish ? FINISH_WORDS[meta.finish] || meta.finish : ''],
      ['Cost', money(meta.turn_cost ?? meta.cost)],
    ].filter(([, value]) => value);
    return ['Answer details', ...rows.map(([label, value]) => `${label}\t${value}`)].join('\n');
  }

  /**
   * Build the answer of the model, with a line under it that says who answered, how fast and how much it cost.
   * @param {Object} event the `assistant` event
   * @returns {HTMLElement} the answer
   */
  function answerNode(event) {
    // the line only has what the provider reported
    const meta = event.meta || {};
    const parts = [
      meta.provider ? `via ${meta.provider}` : '', meta.seconds ? `${meta.seconds}s` : '',
      meta.prompt_tokens ? `${meta.prompt_tokens} in · ${meta.completion_tokens || 0} out tokens` : '',
    ].filter(Boolean);
    // the results of the scripts of this turn are shown inside the answer, so the copy button takes them too
    const results = state.results.splice(0);
    const whole = [event.text, ...results.map((card) => card.copyText)].filter(Boolean).join('\n\n');

    // Markdown becomes real blocks; the copy button takes the raw text
    const copy = h('button', { class: 'quiet-btn accent copy-btn', type: 'button', text: 'Copy', title: 'Copy the answer and the results shown in it' });
    copy.addEventListener('click', () => copyText(whole, copy));
    const again = h('button', { class: 'quiet-btn accent regen', type: 'button', text: 'Regenerate', title: 'Ask the model for another answer to the same message' });
    again.addEventListener('click', resendLast);
    const text = h('div', { class: 'assistant-text' }, [renderMarkdown(event.text, event.restored)]);
    return h('div', { class: 'answer' }, [
      text,
      ...results,
      h('div', { class: 'answer-foot' }, [parts.length ? h('span', { class: 'answer-meta', text: parts.join(' · '), 'data-tip': metricsTip(meta), tabindex: '0' }) : '', again, copy]),
    ]);
  }

  /**
   * Show how much the last request used of the model's context, next to the model name.
   * @param {Object} meta the stats of the answer
   */
  function showContext(meta) {
    // the prompt tokens are the whole conversation the model was given for this answer
    meter.meta = meta;
    const used = meta.prompt_tokens;
    const limit = meter.limit;
    const short = (count) => (count >= 1000 ? `${(count / 1000).toFixed(count >= 100000 ? 0 : 1)}k` : `${count}`);
    const parts = [];
    if (used) parts.push(limit ? `${short(used)} of ${short(limit)} tokens` : `${short(used)} tokens in context`);
    if (meter.cost) parts.push(money(meter.cost));

    // it turns into a warning when the conversation is long for this model, or for any model when its limit is unknown
    const label = $('context-used');
    label.textContent = parts.join(' · ');
    const high = used > (limit ? limit * CONTEXT_WARNING_SHARE : CONTEXT_WARNING);
    label.classList.toggle('high', Boolean(high));
    const lines = [];
    if (used) {
      lines.push(`Context\nTokens the model was given for the last answer: the whole conversation${limit ? `, out of the ${limit.toLocaleString('en-US')} it takes` : ''}.`);
      lines.push(high ? 'It is getting long: older messages are summarized for you, or start a new chat to keep answers fast and cheap.' : '');
    }
    if (meter.cost) lines.push('Cost\nWhat the provider reported charging for the answers of this chat since it was opened here, those you asked again included.');
    label.dataset.tip = lines.filter(Boolean).join('\n');
  }

  /**
   * Learn how many tokens the model takes, once per model, and show it next to the counter.
   */
  async function loadContextLimit() {
    // the catalog is read in the background; a failure only leaves the limit unknown
    if (meter.limitFor === state.model) return;
    meter.limitFor = state.model;
    meter.limit = null;
    const result = await call('context_limit');
    meter.limit = result.error ? null : result.limit;
    showContext(meter.meta);
  }

  /**
   * React to one event of the agent.
   * @param {Object} event the event from `poll`
   */
  function handleEvent(event) {
    // the answer, the tool calls and the questions all go to the chat
    if (event.type === 'user') {
      state.steps = null;
      addChat(userMessage(event.text));
    }
    else if (event.type === 'assistant') {
      closeSteps();
      meter.cost += Number(event.meta?.turn_cost ?? event.meta?.cost ?? 0);
      showContext(event.meta || {});
      addChat(answerNode(event));
      markLastAnswer();
      if (!state.replaying) loadContextLimit();
    }
    else if (event.type === 'tool') {
      addStep(toolCard(event));
      if (state.busy) setWorking(`Running ${event.kind || 'a tool'}`);
    }
    else if (event.type === 'tool_end') {
      const note = state.toolCards.get(event.id);
      if (note) {
        note.textContent = [event.status === 'running' ? '' : event.status, event.note].filter(Boolean).join(' · ');
        if (event.change && !state.replaying) note.append(undoButton(event.change));
      }
      if (state.busy && event.status !== 'running') setWorking(`Waiting for ${state.model || 'the model'}`);
    } else if (event.type === 'confirm') addChat(confirmCard(event));
    else if (event.type === 'done') {
      // a question left without an answer when the turn ends was denied by the window
      for (const expire of [...state.openQuestions]) expire();
    }
    else if (event.type === 'compacted') {
      addChat(h('div', { class: 'assistant-text dim', text: `${event.count} earlier messages were summarized to keep the conversation small.` }));
      showContext({});
    }
    else if (event.type === 'stopped') {
      closeSteps();
      flushResults();
      addChat(h('div', { class: 'assistant-text dim', text: 'Stopped.' }));
    }
    else if (event.type === 'error') {
      flushResults();
      addChat(turnErrorCard(event.text));
    } else if (event.type === 'local') {
      // the real result belongs to the answer that follows: it is shown inside it, not as a second reply
      state.results.push(resultCard(event));
    } else if (event.type === 'images') {
      state.results.push(imagesCard(event));
    }
  }

  /**
   * Split the output of a run into its parts.
   * @param {string} text `exit code: N`, then `stdout:` and `stderr:` blocks
   * @returns {{code: string, stdout: string, stderr: string}} the parts
   */
  function parseRunOutput(text) {
    // the first line is the status; each block starts with its label
    const parts = { code: '', stdout: '', stderr: '' };
    let current = null;
    for (const line of text.split('\n')) {
      const status = line.match(/^exit code: (.*)$/);
      if (status && current === null && !parts.code) parts.code = status[1];
      else if (line === 'stdout:' || line === 'stderr:') current = line.slice(0, -1);
      else if (current) parts[current] += `${line}\n`;
      else if (!status) parts.stdout += `${line}\n`;
    }
    parts.stdout = parts.stdout.replace(/\n+$/, '');
    parts.stderr = parts.stderr.replace(/\n+$/, '');
    return parts;
  }

  // a cell that holds a number, a date or an amount: some digits and no letters, but for the code of a currency
  const NUMBER_CELL = /^[^\p{L}]*\d[^\p{L}]*([A-Z]{3})?$/u;

  /**
   * Tell whether the first row of a printed table holds the names of its columns.
   * @param {Array<Array<string>>} table the rows
   * @returns {boolean} true when no cell of the first row is a number and a column under it is made of numbers
   */
  function hasHeader([first, ...rest]) {
    return rest.length > 0 && !first.some((cell) => NUMBER_CELL.test(cell))
      && first.some((_, col) => rest.every((row) => NUMBER_CELL.test(row[col])));
  }

  /**
   * Split the output of a script into tables and plain lines.
   *
   * A line with ` | ` is a table row, and consecutive rows form one table. A line without it, such as a heading
   * written as `== name ==`, stays outside the table, so each heading sits above its own rows.
   * @param {string} text the output
   * @returns {Array<Object>|null} blocks `{table: rows, header: names or null}` or `{line, heading}`, or null when there is no table
   */
  function asBlocks(text) {
    // a trailing separator, even a repeated one, is not an empty column
    const blocks = [];
    let rows = 0;
    for (const line of text.split('\n')) {
      if (!line.trim()) continue;
      if (!line.includes(' | ')) {
        const heading = /^=+\s*(.*?)\s*=*$/.exec(line.trim());
        blocks.push({ line: heading && line.trim().startsWith('==') ? heading[1] : line.trim(), heading: line.trim().startsWith('==') });
        continue;
      }
      const cells = line.replace(/(\s*\|\s*)+$/, '').split(' | ').map((cell) => cell.trim());
      const last = blocks[blocks.length - 1];
      if (last && last.table) last.table.push(cells);
      else blocks.push({ table: [cells] });
      rows += 1;
    }
    if (rows < 2) return null;

    // the rows of a table get the same number of columns, and empty last columns are dropped
    for (const block of blocks.filter((item) => item.table)) {
      const width = Math.max(...block.table.map((row) => row.length));
      for (const row of block.table) while (row.length < width) row.push('');
      while (width > 1 && block.table.every((row) => !row[block.table[0].length - 1])) for (const row of block.table) row.pop();
      block.header = hasHeader(block.table) ? block.table.shift() : null;
    }
    return blocks;
  }

  /**
   * Copy a text to the clipboard.
   * @param {string} text the text
   * @param {HTMLElement} button the button, which says it worked
   * @param {string} label the text the button shows again afterwards
   */
  async function copyText(text, button, label = 'Copy') {
    // the clipboard API when the window has it, a hidden textarea otherwise
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {
      const area = h('textarea', { style: 'position:fixed;opacity:0', 'aria-hidden': 'true' });
      area.value = text;
      document.body.append(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    button.textContent = 'Copied';
    setTimeout(() => { button.textContent = label; }, 1200);
  }

  /**
   * Build the box with the real output of a script, which only the user sees: a table when the output is one.
   * @param {Object} event the `local` event
   * @returns {HTMLElement} the box
   */
  function resultCard(event) {
    // a script's output is the result of the question; other local notes keep their own title
    const isRun = event.title.startsWith('output of');
    const parts = isRun ? parseRunOutput(event.text) : { code: '', stdout: event.text, stderr: '' };
    const failed = isRun && parts.code && parts.code !== '0';
    const blocks = asBlocks(parts.stdout);
    const rows = blocks ? blocks.flatMap((block) => block.table || []) : null;

    // the body: a table, or the text as it is
    const body = [];
    if (blocks) {
      body.push(h('div', { class: 'result-scroll' }, blocks.map((block) => block.table
        ? h('table', { class: 'result-table' }, [block.header ? h('thead', {}, [h('tr', {}, block.header.map((cell) => h('th', { scope: 'col', text: cell })))]) : '', h('tbody', {}, block.table.map((row) => h('tr', {}, row.map((cell) => h('td', { text: cell })))))])
        : h('div', { class: block.heading ? 'result-section' : 'result-note', text: block.line }))));
    } else if (parts.stdout) {
      body.push(h('pre', { class: 'result-text', text: parts.stdout }));
    } else if (!parts.stderr) {
      body.push(h('div', { class: 'result-empty', text: 'The script printed nothing.' }));
    }
    if (parts.stderr) body.push(h('pre', { class: 'result-text result-err', text: parts.stderr }));

    // the header: what it is, how big, whether it worked, and a copy button
    const copy = h('button', { class: 'quiet-btn accent copy-btn', type: 'button', text: 'Copy', title: 'Copy the output' });
    copy.addEventListener('click', () => copyText(parts.stdout || parts.stderr, copy));
    const size = rows ? `${rows.length} ${rows.length === 1 ? 'row' : 'rows'}` : '';
    const card = h('div', { class: 'card local' }, [
      h('div', { class: 'card-head' }, [
        h('span', { class: 'title', text: isRun ? 'Result' : event.title }),
        h('span', { class: 'result-meta', text: [size, failed ? `failed (exit ${parts.code})` : ''].filter(Boolean).join(' · ') }),
        copy,
      ]),
      ...body,
      h('div', { class: 'result-foot', text: 'The full output, shown only to you. The Detail tab shows what the model gets of it.' }),
    ]);

    // the answer that shows this card copies its output too, the error included when the script failed
    card.copyText = [parts.stdout, parts.stderr].filter(Boolean).join('\n');
    return card;
  }

  /**
   * Build a picture and its buttons.
   * @param {{name: string, src: string}} image the picture, as a data URL
   * @returns {HTMLElement[]} the picture, then the row of the buttons
   */
  function pictureRows(image) {
    const picture = h('img', { class: 'result-image', src: image.src, alt: image.name });
    const note = h('span', { class: 'result-meta' });
    const send = async (openIt) => {
      const result = await call('export_picture', image.name, asPng(picture), openIt);
      if (result.error) note.textContent = result.error;
      else if (result.path) note.textContent = result.hidden ? 'Saved, hidden from the model' : 'Saved';
    };
    const button = (label, openIt) => {
      const node = h('button', { class: 'quiet-btn accent', type: 'button', text: label });
      node.addEventListener('click', () => send(openIt));
      return node;
    };
    return [picture, h('div', { class: 'result-actions' }, [note, button('Open', true), button('Save…', false)])];
  }

  /**
   * Draw a picture into a PNG, at twice its size: an SVG loses whatever it could run when opened elsewhere.
   * @param {HTMLImageElement} picture the loaded picture
   * @returns {string} the PNG as a data URL
   */
  function asPng(picture) {
    const canvas = document.createElement('canvas');
    canvas.width = (picture.naturalWidth || 800) * 2;
    canvas.height = (picture.naturalHeight || 500) * 2;
    const context = canvas.getContext('2d');
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(picture, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/png');
  }

  /**
   * Build the box with the pictures a script made, which only the user sees.
   * @param {Object} event the `images` event
   * @returns {HTMLElement} the box
   */
  function imagesCard(event) {
    const card = h('div', { class: 'card local' }, [
      h('div', { class: 'card-head' }, [h('span', { class: 'title', text: event.images.length === 1 ? 'Chart' : 'Charts' })]),
      ...event.images.flatMap(pictureRows),
      h('div', { class: 'result-foot', text: 'Only you can see this: the model never gets it.' }),
    ]);
    card.copyText = '';
    return card;
  }

  /**
   * Show the results that no answer took, for example when the turn was stopped or failed.
   */
  function flushResults() {
    // each result is shown once
    for (const card of state.results.splice(0)) addChat(card);
  }

  /**
   * Poll the agent until the turn is over.
   */
  async function pollLoop() {
    // keep asking for events while the model is working
    let busy = true;
    while (busy) {
      const result = await call('poll');
      if (result.error) {
        addChat(errorCard(result.error));
        break;
      }
      let finished = false;
      for (const event of result.events) {
        handleEvent(event);
        if (event.type === 'done') finished = true;
      }
      busy = result.busy && !finished;
      // the Detail tab of the live chat fills in while the model works, step by step
      if (!$('sent-pane').closest('[hidden]') && $('sent-pane').isConnected) await refreshFlow();
      if (busy) await new Promise((resolve) => setTimeout(resolve, POLL_MILLISECONDS));
    }

    // the turn changed things: files, runs and the counts
    setBusy(false);
    await loadTree();
    await reloadCleanTabs();
    await refreshSent();
    if (isShownView('runs')) await refreshRuns();
  }

  // ---------------------------------------------------------------- messages of the user

  /**
   * Build a message of the user, with the actions that belong to it: copy it, and change it and send it again.
   * @param {string} message the text as written
   * @returns {HTMLElement} the message
   */
  function userMessage(message) {
    // the buttons show on hover and on keyboard focus, so a long chat stays calm
    const copy = h('button', { class: 'quiet-btn accent', type: 'button', text: 'Copy', title: 'Copy your message' });
    copy.addEventListener('click', () => copyText(message, copy));
    const edit = h('button', { class: 'quiet-btn accent', type: 'button', text: 'Edit', title: 'Change this message and send it again: the answers after it are dropped' });
    const node = h('div', { class: 'user-msg' }, [
      h('div', { class: 'bubble-user', text: message }),
      h('div', { class: 'msg-actions' }, [copy, edit]),
    ]);
    node.dataset.text = message;
    edit.addEventListener('click', () => editMessage(node));
    return node;
  }

  /**
   * Replace a message of the user by a box where it can be changed, and send the new text in its place.
   * @param {HTMLElement} node the message
   */
  function editMessage(node) {
    // only the chat the model writes in can be changed, and not while it works
    if (!canRewind(node)) return;
    const area = h('textarea', { class: 'field-input edit-area', rows: '3', 'aria-label': 'Your message' });
    area.value = node.dataset.text;
    const close = () => { form.remove(); node.hidden = false; };
    const send = h('button', { class: 'primary-btn', type: 'button', text: 'Send again', on: { click: () => { close(); resend(node, area.value.trim()); } } });
    const form = h('div', { class: 'edit-box' }, [
      area,
      h('div', { class: 'edit-actions' }, [
        h('span', { class: 'note', text: 'The answers after this message are dropped.' }),
        h('button', { class: 'ghost-btn', type: 'button', text: 'Cancel', on: { click: close } }),
        send,
      ]),
    ]);

    // Ctrl or Cmd with Enter sends, Escape gives up
    area.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') close();
      else if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) send.click();
    });
    node.hidden = true;
    node.after(form);
    area.focus();
  }

  /**
   * Tell whether a message can be gone back to: it is in the chat the model writes in, and the model is not working.
   * @param {HTMLElement} node the message
   * @returns {boolean} true if it can; otherwise the reason is shown
   */
  function canRewind(node) {
    // a chat on screen that is not the live one is only read until its tab is clicked
    if (state.busy) return false;
    if (node.closest('.chat-log') !== liveLog()) {
      showNotice('Click the tab of this chat first: the model writes in the chat that is open.');
      return false;
    }
    return true;
  }

  /**
   * Go back to a message of the user and send a text in its place; the later messages and answers are dropped.
   * @param {HTMLElement} node the message to replace
   * @param {string} message the new text, the same text to ask again
   */
  async function resend(node, message) {
    // the position counts from the last message, which is how Python finds it in the conversation
    if (!message || !canRewind(node)) return;
    const nodes = [...liveLog().querySelectorAll('.user-msg')];
    const started = await call('send', message, nodes.length - nodes.indexOf(node));
    if (failed(started)) return;

    // what is left of the chat is drawn again, then the new message and the answer to come; the answers that were
    // dropped were charged all the same, so the total of the chat keeps them
    const spent = meter.cost;
    state.replaying = true;
    clearChat();
    for (const event of started.events) handleEvent(event);
    state.replaying = false;
    meter.cost = spent;
    showContext(meter.meta);
    state.lastMessage = message;
    addChat(userMessage(message), true);
    setBusy(true);
    pollLoop();
  }

  /**
   * Ask again for the answer to the last message: the same text, with the answer that followed it dropped.
   */
  async function resendLast() {
    // the card of a failed turn and the button of the last answer both come here
    const nodes = liveLog().querySelectorAll('.user-msg');
    const last = nodes[nodes.length - 1];
    if (last) await resend(last, last.dataset.text);
  }

  /**
   * Mark the last answer of the live chat, which is the only one that offers to be generated again.
   */
  function markLastAnswer() {
    // asking again for an old answer would drop everything after it, so only the last one has the button
    const answers = liveLog().querySelectorAll('.answer');
    answers.forEach((answer) => answer.classList.remove('last'));
    if (answers.length) answers[answers.length - 1].classList.add('last');
  }

  /**
   * Turn the title of a saved chat into a box where it can be changed.
   * @param {Object} chat the chat
   * @param {HTMLElement} item its row in the list
   */
  function renameChat(chat, item) {
    // Enter and leaving the box keep the new title, Escape keeps the old one
    const title = item.querySelector('.chat-title');
    const input = h('input', { class: 'field-input chat-rename', type: 'text', value: chat.title, maxlength: '60', 'aria-label': `New title for ${chat.title}` });
    title.replaceWith(input);
    input.addEventListener('click', (event) => event.stopPropagation());
    input.focus();
    input.select();
    let finished = false;
    const finish = async (save) => {
      if (finished) return;
      finished = true;
      const next = input.value.trim();
      if (save && next && next !== chat.title) {
        const result = await call('rename_chat', chat.id, next);
        if (!failed(result)) {
          // the tab of the chat shows the new title too
          for (const [id, view] of state.chatViews) if (view.chatId === chat.id && VIEWS[id]) VIEWS[id].title = result.title;
          renderTabs();
        }
      }
      refreshChats();
    };
    input.addEventListener('keydown', (event) => {
      event.stopPropagation();
      if (event.key === 'Enter') finish(true);
      else if (event.key === 'Escape') finish(false);
    });
    input.addEventListener('blur', () => finish(true));
  }

  // ---------------------------------------------------------------- saved chats




  /**
   * Draw the list of saved chats.
   */
  async function refreshChats() {
    // archived chats are hidden unless asked for
    const result = await call('chats', $('chats-search').value.trim());
    if (failed(result)) return;
    const list = $('chats-list');
    clear(list);
    const showArchived = $('chats-archived').checked;
    const shown = result.chats.filter((chat) => showArchived || !chat.archived);
    if (!shown.length) {
      const searching = $('chats-search').value.trim();
      list.append(h('div', { class: 'empty-note', text: searching ? 'No chat has this text.' : result.chats.length ? 'No chats to show: the archived ones are hidden.' : 'No saved chats yet.' }));
    }
    for (const chat of shown) {
      const when = new Date(chat.updated * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
      list.append(h('div', {
        class: `chat-item${chat.id === result.current ? ' current' : ''}${chat.archived ? ' archived' : ''}`,
        on: {
          click: (event) => { if (!event.target.closest('button')) openChat(chat.id, chat.title); },
          contextmenu: (event) => { event.preventDefault(); chatMenu(chat, event.currentTarget, event); },
        },
      }, [
        h('button', { class: 'chat-main', type: 'button', on: { click: () => openChat(chat.id, chat.title) } }, [
          h('span', { class: 'chat-title', text: chat.title, title: chat.title }),
          h('span', { class: 'chat-meta', text: `${when} · ${chat.messages} ${chat.messages === 1 ? 'message' : 'messages'}${chat.archived ? ' · archived' : ''}` }),
        ]),
        h('button', {
          class: 'icon-btn chat-more', type: 'button', 'data-icon': 'more', title: 'Rename, archive or delete',
          'aria-label': `More actions for ${chat.title}`, 'aria-haspopup': 'menu',
          on: { click: (event) => { event.stopPropagation(); chatMenu(chat, event.currentTarget.closest('.chat-item'), event.currentTarget); } },
        }),
      ]));
    }
    drawIcons(list);
  }

  /**
   * Open the menu of a saved chat, under its button or at the pointer: rename, archive or restore, delete.
   * @param {Object} chat the chat
   * @param {HTMLElement} item its row in the list
   * @param {HTMLElement|MouseEvent} from the button it opens under, or the right click
   */
  function chatMenu(chat, item, from) {
    // each entry closes the menu first, so a dialog never opens over it
    const entry = (label, action, extra = '') => h('button', {
      class: `ctx-item${extra}`, role: 'menuitem', on: { click: () => { closeMenu(); action(); } },
    }, [label]);
    const items = [
      entry('Open', () => openChat(chat.id, chat.title)),
      entry('Rename…', () => renameChat(chat, item)),
      entry(chat.archived ? 'Restore' : 'Archive', async () => { await call('archive_chat', chat.id, !chat.archived); refreshChats(); }),
      h('div', { class: 'ctx-sep', role: 'separator' }),
      entry('Delete…', () => removeChat(chat), ' danger'),
    ];
    const button = item.querySelector('.chat-more');
    const place = from instanceof MouseEvent ? { x: from.clientX, y: from.clientY } : { below: from.getBoundingClientRect() };
    showFloatingMenu(items, place, { onEscape: () => button.focus() });
  }

  /**
   * Delete a chat after the user confirms.
   * @param {Object} chat the chat
   */
  async function removeChat(chat) {
    // a deleted chat cannot be recovered
    const sure = await askDialog(`Delete "${chat.title}" for good?`, { text: 'It cannot be recovered.', ok: 'Delete', danger: true });
    if (!sure) return;
    const result = await call('delete_chat', chat.id);
    if (failed(result)) return;
    if (result.reset) {
      // the live tab becomes an empty chat, which the window saves under a new id with its next message
      clearChat();
      state.chatViews.get(state.liveView).chatId = null;
    }
    for (const [id, view] of [...state.chatViews]) {
      if (view.chatId === chat.id && id !== state.liveView) {
        state.chatViews.delete(id);
        removeView(id);
      }
    }
    refreshChats();
  }

  /**
   * Show whether the model is working.
   * @param {boolean} busy true while a turn runs
   */
  function setBusy(busy) {
    state.busy = busy;
    if (busy) state.steps = null;
    if (!busy) flushResults();
    $('btn-send').hidden = busy;
    $('btn-stop').hidden = !busy;
    // an answer ends with the model it started with
    for (const button of document.querySelectorAll('.composer-btn')) button.disabled = busy;
    clearInterval(state.workingTimer);
    if (!busy) closeSteps();
    $('working').hidden = !busy;
    if (!busy) return;

    // a line above the composer says what is going on and for how long
    state.workingSince = Date.now();
    setWorking(`Waiting for ${state.model || 'the model'}`);
    state.workingTimer = setInterval(() => setWorking(), 500);
  }

  /**
   * Update the line that says what the agent is doing; without text it only refreshes the seconds.
   * @param {string} [text] what is happening
   */
  function setWorking(text) {
    // keep the last text between refreshes
    if (text) state.workingText = text;
    const seconds = Math.floor((Date.now() - state.workingSince) / 1000);
    $('working').textContent = `${state.workingText} · ${seconds}s`;
  }

  /**
   * Give the message box the height of its text; the style sheet says how far it can grow.
   */
  function fitPrompt() {
    // a box off the page has no height to read, so it keeps the one of its single row
    const box = $('prompt');
    box.style.height = 'auto';
    if (box.scrollHeight) box.style.height = `${box.scrollHeight}px`;
  }

  /**
   * Put a text in the message box.
   * @param {string} text the text, empty to clear it
   */
  function setPrompt(text) {
    $('prompt').value = text;
    fitPrompt();
  }

  /**
   * Send the message in the composer.
   */
  async function sendMessage() {
    // show the message as written, and let Python run the turn
    const box = $('prompt');
    const message = box.value.trim();
    if (!message || state.busy) return;
    // the box is cleared below without an input event, so the list is closed here
    $('cmd-suggest').hidden = true;
    if (message.startsWith('/')) {
      setPrompt('');
      await runCommand(message);
      return;
    }
    const started = await call('send', message);
    if (failed(started)) return;
    setPrompt('');
    state.lastMessage = message;
    addChat(userMessage(message), true);
    await rememberLiveChat();
    setBusy(true);
    pollLoop();
  }


  // the suggestion list above the box: which entry the arrow keys point at
  let suggestIndex = 0;
  let suggestItems = [];

  /**
   * Show the commands that start with what is typed after a slash, or hide the list.
   * Shown only while the box holds one word that begins with `/`.
   */
  function updateSuggestions() {
    // the list is shown only while the box holds a single word starting with a slash
    const box = $('prompt');
    const list = $('cmd-suggest');
    const typed = box.value;
    suggestItems = /^\/\S*$/.test(typed)
      ? Object.entries(slashCommands()).filter(([command]) => command.startsWith(typed.toLowerCase()))
      : [];
    if (!suggestItems.length) {
      list.hidden = true;
      list.replaceChildren();
      box.removeAttribute('aria-activedescendant');
      return;
    }
    // the first entry is selected again whenever the text changes
    suggestIndex = Math.min(suggestIndex, suggestItems.length - 1);
    list.replaceChildren(...suggestItems.map(([command, meaning], index) => h('button', {
      id: `suggest-option-${index}`, class: `cmd-item${index === suggestIndex ? ' active' : ''}`, type: 'button',
      role: 'option', 'aria-selected': String(index === suggestIndex), tabindex: '-1',
      on: { mousedown: (event) => { event.preventDefault(); pickSuggestion(command); } },
    }, [h('span', { class: 'cmd-name', text: command }), h('span', { class: 'cmd-mean', text: meaning })])));
    list.hidden = false;
    box.setAttribute('aria-activedescendant', `suggest-option-${suggestIndex}`);
  }

  /**
   * Move the selection in the suggestion list by one step, wrapping around.
   * @param {number} step 1 for down, -1 for up
   */
  function moveSuggestion(step) {
    // wrap around at both ends, like a menu
    suggestIndex = (suggestIndex + step + suggestItems.length) % suggestItems.length;
    updateSuggestions();
  }

  /**
   * Put a command in the box, with a space so the user can add arguments, and keep the focus there.
   * @param {string} command the command, such as `/help`
   */
  function pickSuggestion(command) {
    // the trailing space hides the list, and the user can go on typing
    const box = $('prompt');
    box.value = `${command} `;
    box.focus();
    updateSuggestions();
  }


  // ---------------------------------------------------------------- sent tab and status

  /**
   * Draw the line under the lanes: who answered the last call, how fast and with how many tokens.
   * @param {Object} sent the answer of `sent`
   */
  function drawSent(sent) {
    // nothing to say before the first call
    const stats = sent.stats || {};
    $('sent-footer').dataset.tip = metricsTip({ ...stats, model: sent.model });
    $('sent-footer').textContent = (sent.messages || []).length ? [
      'Last call:', sent.model, stats.provider ? `via ${stats.provider}` : '', stats.seconds ? `${stats.seconds}s` : '',
      stats.prompt_tokens ? `${stats.prompt_tokens} in · ${stats.completion_tokens || 0} out` : '',
    ].filter(Boolean).join(' ') : '';
  }

  /**
   * Show in the protection strip which kinds of action are allowed without asking, with a way to take it back.
   */
  async function refreshAuto() {
    // nothing is shown when every action still asks
    const result = await call('auto_allow', false);
    if (!result.error) $('mode-select').value = result.mode;
    const button = $('st-auto');
    button.hidden = Boolean(result.error) || !result.groups.length;
    // its strip takes room above the chat, so it is only there while the pill is
    $('protection').hidden = button.hidden;
    const web = result.mode === 'auto' && [...state.nodes.values()].some((node) => node.tool === 'internet' && node.level !== 1);
    if (!button.hidden) button.textContent = `Auto-allow: ${result.groups.join(', ')}${web ? ' (tools with internet still ask)' : ''} · turn off`;
  }

  // the lanes of the Detail tab: one set, which moves with the live chat like the composer
  const detailLanes = createLanes($('sent-lanes'), {
    empty: 'Nothing has left this computer in this chat yet. Send a message: each step appears here, in order.',
    scroller: () => $('sent-lanes'),
  });

  /**
   * Draw the new steps of the live chat in the lanes of the Detail tab.
   */
  async function refreshFlow() {
    // only the steps not drawn yet; another chat starts the lanes again
    const [since, generation] = detailLanes.since();
    detailLanes.update(await call('flow', since, generation));
  }

  /**
   * Draw the Detail tab: the lanes, the last call and the values protected in this session, per level.
   */
  async function refreshSent() {
    await refreshFlow();
    const sent = await call('sent');
    if (sent.error) return;
    drawSent(sent);

    // the counts are only shown once something has been sent: "4 Clear" next to "nothing sent" contradicts
    const rows = $('sent-counts');
    const levels = sent.levels.filter((entry) => entry.parts.length);
    rows.hidden = !(sent.messages || []).length || !levels.length;
    clear(rows);
    for (const entry of levels) {
      const value = entry.parts.map((part) => part.toLowerCase().replaceAll('_', ' ').replace(/ (\d+)$/, ' ×$1')).join(', ');
      rows.append(h('span', { class: `lv${entry.level}`, title: `${levelLabel(entry.level)} in this session: ${value}` }, [
        h('b', { text: `${entry.label}:` }), h('span', { text: value }),
      ]));
    }
  }

  /**
   * Draw the status bar, which recalls what the level numbers mean.
   */
  function renderStatus() {
    renderBanner();
  }

  // ---------------------------------------------------------------- model settings

  // what the settings sheet shows: the providers, the models of the selected one, the saved values and the choices
  const settingsState = {
    models: [], efforts: [], sorts: [], catalog: true, loadToken: 0,
    providers: [], profiles: [], modelsBy: {}, confirmed: [], provider: '', active: '',
  };
  const MAX_LISTED_MODELS = 200;
  const makerOf = (item) => item.id.split('/')[0];
  const MODEL_ORDERS = {
    output: (a, b) => (a.completion ?? Infinity) - (b.completion ?? Infinity),
    context: (a, b) => (b.context ?? 0) - (a.context ?? 0),
    name: (a, b) => a.name.localeCompare(b.name),
  };
  const SORT_LABELS = { price: 'cheapest first', throughput: 'fastest output first', latency: 'lowest latency first' };
  const ADD_PROVIDER = '__add__';
  const CATALOG_NOTE = 'Only models that can use tools and have an endpoint on the zero data retention list of OpenRouter. Prices per million tokens, input / output.';

  /**
   * Write a price per million tokens.
   * @param {?number} value dollars per million tokens, or null
   * @returns {string} for example `$0.10`
   */
  function price(value) {
    return value === null || value === undefined ? '?' : `$${value < 1 ? value.toFixed(2) : value.toFixed(1)}`;
  }

  /**
   * Write a context length in thousands of tokens.
   * @param {?number} tokens the context length
   * @returns {string} for example `200k context`
   */
  function contextText(tokens) {
    return tokens ? `${Math.round(tokens / 1000)}k context` : '';
  }

  /**
   * The provider selected in the sheet.
   * @returns {Object} its description, as Python gives it
   */
  function selectedProvider() {
    return settingsState.providers.find((item) => item.id === settingsState.provider) || settingsState.providers[0];
  }

  /**
   * Open the settings sheet with the saved values, then show the selected provider and its models.
   * @param {string|Event} [pane] the tab to show, `model` when a button passes its event
   */
  async function openSettings(pane) {
    // a notice that sends the user here would only cover the buttons of the sheet
    hideNotice();
    // the saved values, the providers and the choices come from Python
    const result = await call('settings');
    if (failed(result)) return;
    Object.assign(settingsState, {
      efforts: result.efforts, sorts: result.sorts, providers: result.providers,
      profiles: [...result.settings.providers], modelsBy: { ...result.settings.models },
      confirmed: [...result.settings.privacy_confirmed], provider: result.active, active: result.active,
    });
    renderProviders();
    fillSettings(result.settings);
    settingsState.dirty = false;
    $('privacy-lines').textContent = [
      result.privacy.zdr ? 'only endpoints on the zero data retention list of OpenRouter' : 'any endpoint',
      result.privacy.data_collection === 'deny' ? 'no provider that collects data' : 'providers that collect data too',
    ].join(', and ');
    showSettingsError('');
    $('provider-add').hidden = true;
    $('settings').hidden = false;
    $('set-key').value = '';
    const tab = typeof pane === 'string' ? pane : 'model';
    setSettingsTab(tab);
    (tab === 'model' ? $('set-provider') : $(`settings-tab-${tab}`)).focus();
    await showProvider(false);
  }

  /**
   * Show one tab of the settings; the tools are listed when their tab is opened.
   * @param {string} pane model, privacy, tools or defaults
   */
  function setSettingsTab(pane) {
    for (const button of document.querySelectorAll('#settings-tabs .sub-tab')) {
      const active = button.dataset.pane === pane;
      button.classList.toggle('active', active);
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
      $(`settings-pane-${button.dataset.pane}`).hidden = !active;
    }
    // tools and defaults apply at once: without a change waiting in another tab, there is nothing to save or cancel
    const applied = (pane === 'tools' || pane === 'defaults') && !settingsState.dirty;
    $('settings-save').hidden = applied;
    $('settings-cancel').textContent = applied ? 'Close' : 'Cancel';
    if (pane === 'tools') showUserTools();
    if (pane === 'defaults') showDefaults();
  }

  /**
   * List the tools of the user in the settings, and the scripts that could become one.
   * @param {Object} [known] what Python returned, when it was just asked
   */
  async function showUserTools(known) {
    const result = known || await call('user_tools');
    if (failed(result)) return;

    // one card per tool: its name, where it runs, what it says of itself, when it asks and what stops it
    $('tools-list').replaceChildren(...result.tools.map((tool) => {
      const node = state.nodes.get(tool.path) || { path: tool.path, name: tool.path.split('/').pop(), tool: tool.internet ? 'internet' : 'sandbox' };
      const mode = h('select', { class: 'field-input', 'data-path': tool.path, 'aria-label': `Where ${tool.path} runs`, on: { change: () => changeTool(node, mode.value) } },
        Object.entries(TOOL_MODES).map(([value, { label }]) => h('option', { value, text: label })));
      mode.value = node.tool;
      const quiet = tool.commands.map((name) => name.slice(tool.path.length).trim() || 'the script without arguments');
      const again = h('button', { class: 'ghost-btn', type: 'button', text: 'Ask again',
        on: { click: async () => { await showUserTools(await call('ask_tool_again', tool.path)); $('tool-script').focus(); } } });
      return h('li', { class: 'mytool-item' }, [
        h('div', { class: 'mytool-head' }, [h('strong', { text: tool.name || node.name }), mode]),
        h('div', { class: 'hint mytool-path', text: tool.path }),
        h('div', { class: 'hint', text: tool.about || 'It does not say what it does: write it in its first comment or docstring, so the model knows when to use it.' }),
        ...(tool.internet ? [h('div', { class: 'mytool-head' }, [
          h('span', { class: 'hint', text: quiet.length ? `Asks before each command, except: ${quiet.join(', ')}` : 'Asks before each command.' }),
          ...(quiet.length ? [again] : []),
        ])] : []),
        ...(tool.problem ? [h('div', { class: 'hint mytool-warning', text: `It does not run now: ${tool.problem}.` })] : []),
      ]);
    }));
    if (!result.tools.length) $('tools-list').append(h('li', { class: 'hint', text: 'None yet: the model has only the tools of Ombria. Choose a script below.' }));

    // the scripts that are not tools; those at level 1 are only counted, because they cannot be one
    const others = [...state.nodes.values()].filter((node) => node.tool === 'no');
    const free = others.filter((node) => node.level !== 1).map((node) => node.path).sort();
    const hidden = others.length - free.length;
    $('tool-script').replaceChildren(
      h('option', { value: '', text: free.length ? 'Choose a script…' : 'No other script in this project' }),
      ...free.map((path) => h('option', { value: path, text: path })),
    );
    $('tool-mode').replaceChildren(...['sandbox', 'internet'].map((mode) => h('option', { value: mode, text: TOOL_MODES[mode].label })));
    $('tool-add').disabled = true;
    $('tools-others').textContent = `Scripts that are not tools: ${free.length}. `
      + `${hidden ? `${hidden} more at level 1 cannot be tools: the model must not know they exist. ` : ''}`
      + 'You can also select a script in the tree and choose next to its level.';
    $('tools-note').textContent = `The list is saved in ${result.path}, outside every project: neither the model nor a folder you download can add a tool.`;
  }

  /**
   * Change where a script runs from the settings, then list the tools again: also after a "no", to put the choice back.
   * @param {Object} node the script
   * @param {string} mode `no`, `sandbox` or `internet`
   */
  async function changeTool(node, mode) {
    await chooseTool(node, mode);
    await showUserTools();
    // the list was drawn again: the keyboard goes back to the choice of the same script, or to the one that adds one
    const same = [...document.querySelectorAll('#tools-list select')].find((item) => item.dataset.path === node.path);
    (same || $('tool-script')).focus();
  }

  /** Show the saved choices in the tab of the defaults. */
  function showDefaults() {
    const { preferences } = state;
    $('default-table').value = preferences.table_on_open ? 'table' : 'text';
    $('default-freeze').checked = preferences.freeze_first_column;
    $('default-font').replaceChildren(...Object.entries(FILE_FONTS).map(([id, [title]]) => h('option', { value: id, text: title })));
    $('default-font').value = preferences.file_font;
    $('default-size').value = preferences.file_font_size;
    $('default-walkthrough').checked = preferences.show_walkthrough;
    syncSliders();
  }

  /**
   * Save one default, and use it at once.
   * @param {string} name the preference
   * @param {boolean|number|string} value the new value
   */
  async function saveDefault(name, value) {
    const saved = await call('set_preference', name, value);
    if (failed(saved)) { showDefaults(); return; }
    Object.assign(state.preferences, saved.preferences);
    if (name === 'table_on_open') state.table = value && !state.view;
    applyFileText();
    renderEditor();
  }

  /**
   * Move between the tabs of the settings with the arrows, Home and End, like the tabs of the chat.
   * @param {KeyboardEvent} event the key
   */
  function settingsTabKey(event) {
    const button = event.target.closest('.sub-tab');
    if (!button || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = [...document.querySelectorAll('#settings-tabs .sub-tab')];
    const last = buttons.length - 1;
    const at = buttons.indexOf(button);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? last : event.key === 'ArrowRight' ? (at + 1) % (last + 1) : (at + last) % (last + 1);
    event.preventDefault();
    buttons[next].focus();
    setSettingsTab(buttons[next].dataset.pane);
  }

  /**
   * Fill the list of providers, with a last entry to add one.
   */
  function renderProviders() {
    const select = $('set-provider');
    clear(select);
    for (const item of settingsState.providers) select.append(h('option', { value: item.id, text: item.name }));
    select.append(h('option', { value: ADD_PROVIDER, text: 'Add a provider…' }));
    select.value = settingsState.provider;
  }

  /**
   * Switch the sheet to another provider, keeping the model typed for the previous one.
   */
  async function changeProvider() {
    // the last entry opens the form to add one, and the selection stays where it was
    const select = $('set-provider');
    if (select.value === ADD_PROVIDER) {
      select.value = settingsState.provider;
      $('provider-add').hidden = false;
      $('new-provider-name').focus();
      return;
    }

    // remember the model of the provider left, and bring back the one of the provider chosen
    const model = $('set-model').value.trim();
    if (model) settingsState.modelsBy[settingsState.provider] = model;
    settingsState.provider = select.value;
    $('set-model').value = settingsState.modelsBy[select.value] || '';
    $('provider-add').hidden = true;
    showSettingsError('');
    await showProvider(false);
  }

  /**
   * Show what belongs to the selected provider: where requests go, its key, its privacy, its choices and its models.
   * @param {boolean} refresh fetch its models again even when the last list is recent
   */
  async function showProvider(refresh) {
    // where the requests go, always visible
    const provider = selectedProvider();
    $('provider-host').textContent = provider.privacy === 'local'
      ? `Requests go to ${provider.host}, on this computer.` : `Requests go to ${provider.host}.`;
    $('provider-remove').hidden = !provider.custom || provider.id === settingsState.active;

    // a provider that cannot promise zero data retention is used only after the user agrees, once
    const unverified = provider.privacy === 'unverified';
    $('provider-confirm-row').hidden = !unverified;
    $('provider-confirm').checked = settingsState.confirmed.includes(provider.id);
    $('provider-confirm-text').textContent = `I understand that Ombria cannot check what ${provider.name} keeps of my `
      + 'requests. Private values still leave only as placeholders.';

    // the key: where to get one, and where it is sent
    $('key-title').textContent = `API key for ${provider.name}`;
    $('key-note').textContent = provider.needs_key
      ? `${provider.key_url ? `Get a key at ${provider.key_url}. ` : ''}It is saved on this computer, in a file only you can read, and is sent only to ${provider.host}.`
      : `${provider.name} runs on this computer and needs no key: add one only if your server asks for it.`;

    // the choices this kind of service understands
    settingsState.efforts = provider.efforts;
    $('effort-field').hidden = !provider.efforts.length;
    $('sort-field').hidden = !provider.routing;
    renderPrivacy(provider);
    refreshKeyStatus();
    refreshAccount();
    renderEfforts($('set-effort').value);
    await loadModels(refresh);
  }

  /**
   * Say what can be promised about what the selected provider keeps.
   * @param {Object} provider the provider
   */
  function renderPrivacy(provider) {
    // OpenRouter has its own panel; for the others one honest sentence
    $('privacy-title').textContent = `Privacy on ${provider.name}`;
    $('privacy-openrouter').hidden = provider.privacy !== 'zdr';
    $('privacy-other').hidden = provider.privacy === 'zdr';
    $('privacy-other').textContent = provider.privacy === 'local'
      ? `The address of ${provider.name} is on this computer, so requests do not leave it, unless your server sends them elsewhere.`
      : `Ombria masks private values before every request, but cannot ask ${provider.name} for zero data retention or check what it keeps: that depends on your account with ${provider.name} and on its policies.`;
  }

  /**
   * Describe where the key of the selected provider comes from.
   * @param {Object} status the status Python gives
   * @param {Object} provider the provider
   * @returns {string} one sentence
   */
  function keyStatusText(status, provider) {
    const variable = provider.key_env[0] || 'environment';
    const texts = {
      none: provider.needs_key ? 'No key is set: add yours to start a chat.' : 'No key is set, and none is needed.',
      secrets: 'A key is saved on this computer.',
      environment: `The key comes from the ${variable} variable, which wins over a key saved here.`,
      'key file': 'The key comes from the file named by API_KEY_PATH in the way Ombria was started, and wins over a key saved here. Started another way (from a terminal, a script), Ombria does not have it: save the key here to use it however it is started.',
    };
    return texts[status.source] || '';
  }

  /**
   * Show where the key comes from. Python tells only the place, never the key.
   * @returns {Promise<Object>} the status, or an error
   */
  async function refreshKeyStatus() {
    const provider = selectedProvider();
    const status = await call('api_key_status', provider.id);
    if (status.error) {
      $('key-status').textContent = status.error;
      return status;
    }
    $('key-status').textContent = keyStatusText(status, provider);
    $('key-remove').disabled = status.source !== 'secrets';
    $('set-key').placeholder = status.set ? 'Paste a new key to replace it' : 'Paste the key';
    return status;
  }

  // the provider groups of an OpenRouter account, as the key reports them
  const LAB_NAMES = { anthropic: 'Anthropic', openai: 'OpenAI', google: 'Google', xai: 'xAI', other: 'the others' };

  /**
   * Describe a training setting of the account.
   * @param {?boolean} off whether training is turned off, or null when the key does not tell
   * @returns {string} the state in words
   */
  function trainingText(off) {
    return off === true ? 'off' : off === false ? 'allowed' : 'not reported';
  }

  /**
   * Show what the OpenRouter account of the key allows. Only the account can change it, so the sheet only reports it.
   */
  async function refreshAccount() {
    // one line per fact, each read from OpenRouter, never assumed; other providers do not report an account
    const list = $('account-lines');
    const lines = (texts) => list.replaceChildren(...texts.map((text) => h('li', { text })));
    if (selectedProvider().privacy !== 'zdr') return lines([]);
    lines(['Reading the account…']);
    const account = await call('provider_account', settingsState.provider);
    if (account.error) return lines([`Not read: ${account.error}.`]);
    if (!account.supported) return lines([]);
    if (!account.set) return lines(['No key yet: nothing to read.']);

    // zero data retention, by the provider groups that require it and those that do not
    const required = account.zdr_required;
    const groups = required ? Object.keys(LAB_NAMES) : [];
    const yes = groups.filter((lab) => required[lab]).map((lab) => LAB_NAMES[lab]);
    const no = groups.filter((lab) => !required[lab]).map((lab) => LAB_NAMES[lab]);
    const zdr = !required ? 'Zero data retention: not reported for this key.'
      : !no.length ? 'Zero data retention required for every provider.'
        : `Zero data retention required for: ${yes.join(', ') || 'none'}. Not required for: ${no.join(', ')}, where endpoints with safety retention can be used.`;
    const expiry = account.expires_at ? `Key expires on ${account.expires_at.slice(0, 10)}.` : 'Key does not expire.';
    lines([
      zdr,
      `Training by providers: ${trainingText(account.paid_training_off)} on paid models, `
        + `${trainingText(account.free_training_off)} on free models.`,
      account.credit_limit ? 'Credit limit on this key: set.' : 'Credit limit on this key: none (OpenRouter recommends one).',
      expiry,
    ]);
  }

  /**
   * Save the key in the box, then empty the box: the key stays in the window only while it is being sent to Python.
   */
  async function saveKey() {
    // read and clear at once, so the key is not left in the field whatever the answer is
    const box = $('set-key');
    const key = box.value;
    box.value = '';
    if (!key.trim()) {
      showSettingsError('Paste the key first.');
      return;
    }
    const result = await call('save_api_key', key, settingsState.provider);
    if (result.error) {
      showSettingsError(result.error);
      return;
    }
    showSettingsError('');
    const status = await refreshKeyStatus();
    if (!status.error && status.source === 'secrets') $('key-status').textContent = 'Key saved. The next message uses it.';
    refreshAccount();
    loadModels(true);
  }

  /**
   * Delete the key saved by the window for the selected provider.
   */
  async function removeKey() {
    const result = await call('remove_api_key', settingsState.provider);
    if (result.error) showSettingsError(result.error);
    else showSettingsError('');
    refreshKeyStatus();
    refreshAccount();
  }

  /**
   * Add a provider by name and address. Python checks the address and saves it; the active provider stays.
   */
  async function addProvider() {
    const result = await call('add_provider', $('new-provider-name').value, $('new-provider-url').value);
    if (result.error) {
      showSettingsError(result.error);
      return;
    }

    // the new provider is listed and selected, with no model yet
    const added = result.provider;
    settingsState.providers.push(added);
    settingsState.profiles.push({ id: added.id, name: added.name, base_url: added.base_url });
    const model = $('set-model').value.trim();
    if (model) settingsState.modelsBy[settingsState.provider] = model;
    settingsState.provider = added.id;
    $('set-model').value = '';
    $('new-provider-name').value = '';
    $('new-provider-url').value = '';
    $('provider-add').hidden = true;
    showSettingsError('');
    renderProviders();
    await showProvider(false);
  }

  /**
   * Remove the selected provider, which the user added, with its key; the sheet goes back to the active provider.
   */
  async function removeProvider() {
    const removed = settingsState.provider;
    const result = await call('remove_provider', removed);
    if (result.error) {
      showSettingsError(result.error);
      return;
    }
    settingsState.providers = settingsState.providers.filter((item) => item.id !== removed);
    settingsState.profiles = settingsState.profiles.filter((item) => item.id !== removed);
    settingsState.confirmed = settingsState.confirmed.filter((item) => item !== removed);
    delete settingsState.modelsBy[removed];
    settingsState.provider = settingsState.active;
    $('set-model').value = settingsState.modelsBy[settingsState.active] || '';
    showSettingsError('');
    renderProviders();
    await showProvider(false);
  }

  /**
   * Try the selected provider with the model in the field. Only fixed words of Ombria are sent.
   */
  async function testConnection() {
    const provider = selectedProvider();
    const model = $('set-model').value.trim();
    const line = $('provider-host');
    if (!model) {
      line.textContent = 'Choose a model first, then test it.';
      return;
    }
    line.textContent = `Testing ${model} on ${provider.host}…`;
    const result = await call('test_connection', provider.id, model);
    if (result.error && result.ok === undefined) line.textContent = `Not tested: ${result.error}`;
    else if (!result.ok) line.textContent = `Not connected: ${result.error}`;
    else {
      line.textContent = `Connected to ${provider.host} in ${result.seconds} s. ${result.tools
        ? 'The model accepts tools.' : 'The model refused tools: Ombria needs them to work on the project, so choose another model.'}`;
    }
  }

  /**
   * Put every slider of the settings where its box is. An empty box means the default: the slider is dimmed then.
   */
  function syncSliders() {
    for (const slider of document.querySelectorAll('#settings input[type="range"]')) syncSlider(slider);
  }

  /**
   * Put one slider where its box is.
   * @param {HTMLInputElement} slider the slider; `data-for` names its box
   */
  function syncSlider(slider) {
    const { value } = $(slider.dataset.for);
    slider.classList.toggle('unset', value === '');
    slider.value = value === '' ? String((Number(slider.min) + Number(slider.max)) / 2) : value;
  }

  /**
   * Keep a slider and its box on the same value, whichever of the two is used.
   * @param {HTMLInputElement} slider the slider
   */
  function linkSlider(slider) {
    const box = $(slider.dataset.for);
    slider.addEventListener('input', () => { box.value = slider.value; slider.classList.remove('unset'); });
    // the release of the slider is a change of the box, for the choices saved at once
    slider.addEventListener('change', () => box.dispatchEvent(new Event('change', { bubbles: true })));
    box.addEventListener('input', () => syncSlider(slider));
  }

  /**
   * Put saved values in the fields of the sheet.
   * @param {Object} values the settings
   */
  function fillSettings(values) {
    // text and numbers; an empty field means the model default
    $('set-model').value = values.model;
    $('set-temperature').value = values.temperature ?? '';
    $('set-max-tokens').value = values.max_tokens ?? '';
    $('set-iterations').value = values.max_tool_iterations;
    $('set-compact').value = values.compact_at;
    $('set-cache').checked = Boolean(values.persistent_cache);

    // the order of providers is one of a fixed list
    const sort = $('set-sort');
    clear(sort);
    for (const name of settingsState.sorts) sort.append(h('option', { value: name, text: SORT_LABELS[name] || name }));
    sort.value = values.sort;
    renderEfforts(values.effort);
    syncSliders();
  }

  /**
   * Offer the reasoning efforts that the chosen model accepts, or those of the provider when it is not in the catalog.
   * @param {?string} chosen the effort to keep selected
   */
  function renderEfforts(chosen) {
    // the efforts of the selected model, from the catalog
    const efforts = effortsOf(settingsState.models, $('set-model').value.trim(), settingsState.efforts);
    const select = $('set-effort');
    clear(select);
    select.append(h('option', { value: '', text: 'model default' }));
    for (const name of efforts) select.append(h('option', { value: name, text: name }));
    select.value = efforts.includes(chosen) ? chosen : '';
  }

  /**
   * The reasoning efforts a model accepts, or those of its provider when the catalog does not say.
   * @param {Array<Object>} models the models of the provider
   * @param {string} id the model
   * @param {Array<string>} offered the efforts the provider accepts
   * @returns {Array<string>} the efforts, in the order of the provider
   */
  function effortsOf(models, id, offered) {
    const model = models.find((item) => item.id === id);
    return model && model.efforts.length ? offered.filter((name) => model.efforts.includes(name)) : offered;
  }

  /**
   * Fetch the models of the selected provider: the public OpenRouter catalog, or the list the provider gives.
   * @param {boolean} refresh fetch again even when the last list is recent
   */
  async function loadModels(refresh) {
    // a newer request wins: switching provider while a list loads drops the old list
    const token = ++settingsState.loadToken;
    const provider = selectedProvider();
    const list = $('model-list');
    clear(list);
    list.append(h('div', { class: 'empty-note', text: `Loading the models of ${provider.name}…` }));
    list.setAttribute('aria-busy', 'true');
    const result = await call('models', refresh, provider.id);
    if (token !== settingsState.loadToken) return;
    list.removeAttribute('aria-busy');
    settingsState.models = result.error ? [] : result.models;
    settingsState.catalog = Boolean(result.catalog);
    $('model-note').textContent = settingsState.catalog ? CATALOG_NOTE
      : `The models ${provider.name} lists. Type a model name below if yours is missing.`;
    if (result.error) {
      clear(list);
      // the messages of other providers already say a name can be typed; the OpenRouter catalog adds it here
      const hint = provider.catalog ? ' You can still type a model id above.' : '';
      list.append(h('div', { class: 'empty-note', text: `${result.error}.${hint}` }));
      return;
    }
    renderModelFilters();
    renderModelList();
    renderEfforts($('set-effort').value);
  }

  /**
   * Offer the makers of the loaded models, keeping the chosen one when it is among them. Only the catalog has the prices
   * and the sizes the list can be ordered by, so without it there is nothing to filter.
   */
  function renderModelFilters() {
    $('model-filters').hidden = !settingsState.catalog;
    const names = new Map();
    for (const item of settingsState.models) {
      // a name reads "Maker: Model"; the id starts with the maker too
      names.set(makerOf(item), item.name.includes(':') ? item.name.split(':')[0] : makerOf(item));
    }
    const select = $('model-maker');
    const chosen = select.value;
    clear(select);
    select.append(h('option', { value: '', text: 'Anyone' }));
    for (const [id, name] of [...names].sort((a, b) => a[1].localeCompare(b[1]))) select.append(h('option', { value: id, text: name }));
    select.value = names.has(chosen) ? chosen : '';
  }

  /**
   * Draw the models of the sheet that match its search.
   */
  function renderModelList() {
    const view = settingsState.catalog ? { maker: $('model-maker').value, order: $('model-order').value } : {};
    drawModels($('model-list'), settingsState, $('model-search').value, $('set-model').value.trim(), (item) => chooseModel(item.id), view);
    $('model-list').scrollTop = 0;
  }

  /**
   * Draw the models that match a search, with the selected one marked; the catalog adds prices and providers.
   * @param {HTMLElement} list where the rows go
   * @param {Object} source the `models`, and `catalog` true when they come with prices and providers
   * @param {string} search what the user typed
   * @param {string} selected the id of the model in use
   * @param {function(Object): void} choose called with the model the user picks
   */
  function drawModels(list, source, search, selected, choose, { maker = '', order = 'price' } = {}) {
    // every word must be in the name or the id, in any order, ignoring case
    const words = search.toLowerCase().split(/\s+/).filter(Boolean);
    const found = source.models.filter((item) => {
      const text = `${item.name} ${item.id}`.toLowerCase();
      return (!maker || makerOf(item) === maker) && words.every((word) => text.includes(word));
    });
    // the catalog comes with the lowest input price first; an unknown value goes last
    if (order !== 'price') found.sort(MODEL_ORDERS[order]);
    clear(list);
    if (!found.length) {
      list.append(h('div', { class: 'empty-note', text: 'No model matches.' }));
      return;
    }

    // one row per model: name and prices, then id and details, when the catalog has them
    for (const item of found.slice(0, MAX_LISTED_MODELS)) {
      const parts = [h('span', { class: 'model-title', text: item.name })];
      if (source.catalog) {
        // strict zero retention first; providers that may keep what their filters flag are named apart
        const safety = item.safety_providers ? `${item.safety_providers} with safety retention` : '';
        const strict = item.zdr_providers ? `${item.zdr_providers} ZDR provider${item.zdr_providers === 1 ? '' : 's'}` : '';
        const providers = strict && safety ? `${strict} + ${safety}` : strict || `only ${safety}`;
        parts.push(
          h('span', { class: 'model-price', text: `${price(item.prompt)} / ${price(item.completion)}` }),
          h('span', { class: 'model-id', text: item.id }),
          h('span', { class: 'model-meta', text: [contextText(item.context), providers].filter(Boolean).join(' · ') }),
        );
      }
      list.append(pressable(h('div', {
        class: 'model-item', role: 'option', 'aria-selected': String(item.id === selected), on: { click: () => choose(item) },
      }, parts)));
    }
    if (found.length > MAX_LISTED_MODELS) {
      list.append(h('div', { class: 'empty-note', text: `${found.length - MAX_LISTED_MODELS} more: refine the search.` }));
    }
  }

  /**
   * Select a model of the list.
   * @param {string} id the model id
   */
  function chooseModel(id) {
    $('set-model').value = id;
    renderModelList();
    renderEfforts($('set-effort').value);
  }

  /**
   * Show or hide the error of the sheet.
   * @param {string} message the error, or an empty text to hide it
   */
  function showSettingsError(message) {
    $('settings-error').textContent = message;
    $('settings-error').hidden = !message;
  }

  /**
   * Save the settings: Python checks every value, and a conversation in progress continues with them.
   */
  async function saveSettings() {
    // the agreement for a provider that cannot promise zero data retention follows its box
    const provider = selectedProvider();
    const model = $('set-model').value.trim();
    let confirmed = settingsState.confirmed.filter((item) => item !== provider.id);
    if (provider.privacy === 'unverified' && $('provider-confirm').checked) confirmed = [...confirmed, provider.id];

    // empty fields mean the model default
    const number = (id) => ($(id).value.trim() === '' ? null : Number($(id).value));
    const result = await call('save_settings', {
      provider: provider.id, model, effort: $('set-effort').value || null, sort: $('set-sort').value,
      temperature: number('set-temperature'), max_tokens: number('set-max-tokens'),
      max_tool_iterations: number('set-iterations'), compact_at: number('set-compact'), persistent_cache: $('set-cache').checked,
      models: model ? { ...settingsState.modelsBy, [provider.id]: model } : settingsState.modelsBy,
      providers: settingsState.profiles, privacy_confirmed: confirmed,
    });
    if (result.error) {
      showSettingsError(result.error);
      return;
    }

    // the new model is shown everywhere
    settingsState.active = result.active;
    settingsState.confirmed = result.settings.privacy_confirmed;
    showModel(result.settings.model, result.settings.effort, provider.efforts);
    closeSettings();
    loadContextLimit();
  }

  /**
   * Close the sheet without saving.
   */
  function closeSettings() {
    $('settings').hidden = true;
    $('btn-settings').focus();
  }

  // ---------------------------------------------------------------- the model and the effort under the message box

  /**
   * Show the model in use and its effort, in the status bar and under the message box.
   * @param {string} model the model, empty when none was chosen yet
   * @param {?string} effort the reasoning effort, or null for the model default
   * @param {Array<string>} efforts the efforts the active provider accepts; with none, the effort is not shown
   */
  function showModel(model, effort, efforts) {
    Object.assign(state, { model, effort: effort || '', efforts });
    $('st-model').textContent = model;

    // the name without its vendor is enough here: the tooltip has all of it
    $('btn-model').querySelector('.composer-btn-text').textContent = model.split('/').pop() || 'Choose a model';
    $('btn-model').dataset.tip = `Model\n${model || 'No model is chosen yet.'}`;
    $('btn-effort').querySelector('.composer-btn-text').textContent = `Effort: ${effort || 'default'}`;
    $('btn-effort').hidden = !efforts.length;
  }

  /**
   * Use another model or effort from the next message on; the other settings stay as they are.
   * @param {string} model the model
   * @param {string} effort the reasoning effort, empty for the model default
   */
  async function switchModel(model, effort) {
    const result = await call('choose_model', model, effort || null);
    if (failed(result)) return;
    showModel(result.settings.model, result.settings.effort, state.efforts);
    loadContextLimit();
  }

  /**
   * Open or close a menu over a button of the composer. It ends with the way to the other model settings.
   * @param {HTMLElement} button the button
   * @param {Array<HTMLElement>} items the entries
   * @param {Object} [options] the options of the menu
   */
  function composerMenu(button, items, options = {}) {
    const all = h('button', { class: 'ctx-item', type: 'button', on: { click: () => { closeMenu(); openSettings(); } } }, ['More model settings…']);
    if (!options.role) all.setAttribute('role', 'menuitem');
    closeMenu();
    showFloatingMenu([...items, h('div', { class: 'ctx-sep', role: 'separator' }), all], { above: button.getBoundingClientRect() }, {
      ...options, onEscape: () => { closeMenu(); button.focus(); },
    });
    button.setAttribute('aria-expanded', 'true');
  }

  /**
   * Open the list of the models of the active provider, with a search field.
   */
  async function openModelMenu() {
    // a second click on the button closes the menu
    const button = $('btn-model');
    if (button.getAttribute('aria-expanded') === 'true') { closeMenu(); return; }

    // the menu opens at once, and the list fills in when the models are known
    let source = null;
    const list = h('div', { class: 'model-list', role: 'listbox', 'aria-label': 'Models of the provider', 'aria-busy': 'true' }, [
      h('div', { class: 'empty-note', text: 'Loading the models…' }),
    ]);
    // the effort stays when the new model accepts it, otherwise the model uses its default
    const choose = (item) => {
      closeMenu();
      button.focus();
      switchModel(item.id, effortsOf(source.models, item.id, state.efforts).includes(state.effort) ? state.effort : '');
    };
    const draw = () => { if (source) drawModels(list, source, search.value, state.model, choose); };
    const search = h('input', {
      class: 'field-input', type: 'search', placeholder: 'Search models…', 'aria-label': 'Search models', spellcheck: 'false', autocomplete: 'off',
      on: {
        input: draw,
        // a click in the field is not a click outside the menu
        click: (event) => event.stopPropagation(),
        // Enter takes the first model found
        keydown: (event) => {
          if (event.key !== 'Enter' || !search.value.trim()) return;
          event.preventDefault();
          list.querySelector('.model-item')?.click();
        },
      },
    });
    composerMenu(button, [search, list], { role: 'dialog', label: 'Choose a model', className: 'model-menu' });

    // the message of an error says what is missing; a model can still be typed in the settings
    const result = await call('models', false);
    list.removeAttribute('aria-busy');
    if (result.error) {
      list.replaceChildren(h('div', { class: 'empty-note', text: `${result.error}.` }));
      return;
    }
    source = result;
    draw();
    list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }

  /**
   * Open the list of the reasoning efforts the model accepts.
   */
  async function openEffortMenu() {
    // a second click on the button closes the menu
    const button = $('btn-effort');
    if (button.getAttribute('aria-expanded') === 'true') { closeMenu(); return; }

    // the efforts of the provider at first, then only those of the model once the catalog is read
    const entry = (name) => h('button', {
      class: `ctx-item${name === state.effort ? ' active' : ''}`, type: 'button', role: 'menuitemradio', 'aria-checked': String(name === state.effort),
      'data-effort': name, on: { click: () => { closeMenu(); button.focus(); switchModel(state.model, name); } },
    }, [name || 'model default']);
    const items = ['', ...state.efforts].map(entry);
    composerMenu(button, [h('div', { class: 'ctx-title', text: 'Reasoning effort' }), ...items]);
    const result = await call('models', false);
    if (result.error) return;
    const accepted = effortsOf(result.models, state.model, state.efforts);
    for (const item of items) {
      const { effort } = item.dataset;
      if (!effort || accepted.includes(effort)) continue;
      // the keyboard is not lost with the entry it was on
      if (item === document.activeElement) items[0].focus();
      item.remove();
    }
  }

  // ---------------------------------------------------------------- start

  /**
   * Connect the buttons and the keyboard.
   */
  function wire() {
    // the icons of the fixed buttons
    drawIcons(document);

    // the menu bar: the menus are drawn from MENUS
    for (const button of document.querySelectorAll('.menu-btn')) {
      button.addEventListener('click', (event) => { event.stopPropagation(); openMenu(button, button.dataset.menu); });
    }
    $('btn-term-strip').addEventListener('click', toggleTerminal);
    wireSashes();
    wireLevelPanel();
    $('tool-more').addEventListener('click', () => openSettings('tools'));

    $('tree').addEventListener('keydown', treeKey);
    // a drop below the rows moves to the project folder
    for (const type of ['dragover', 'drop']) $('tree').addEventListener(type, (event) => dropOnTree(event, ''));
    $('tree').addEventListener('dragleave', (event) => $('tree').classList.remove('drop-into'));

    // the first chat is the panel of the page; the terminal panel holds every terminal
    $('view-chat').append(makeChatPane('chat').pane);
    placeComposer('chat');
    addTerminal('terminal');
    activateTerminal('terminal');
    $('btn-term-new').addEventListener('click', newTerminal);
    // before the terminal and the editor, which would take the function keys for themselves
    document.addEventListener('keydown', runKey, true);
    $('workbench').addEventListener('keydown', tabKey);
    // the button of an empty group opens the walkthrough
    $('workbench').addEventListener('click', (event) => {
      if (event.target.closest('.empty-start')) showView('welcome');
    });

    // the notice stays while the pointer is on it, and goes with its button or after a few seconds
    $('notice-close').addEventListener('click', hideNotice);
    $('notice').addEventListener('mouseenter', () => clearTimeout(noticeTimer));
    $('notice').addEventListener('mouseleave', () => {
      noticeTimer = setTimeout(hideNotice, NOTICE_MILLISECONDS);
    });
    document.addEventListener('keydown', (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        saveActive();
      }
    });

    // the settings sheet: Escape or a click outside closes it
    $('btn-git').addEventListener('click', () => toggleSidebar('git'));
    $('btn-search').addEventListener('click', () => toggleSidebar('search'));
    $('btn-chats').addEventListener('click', () => toggleSidebar('chats'));
    // the + of the saved chats opens an empty chat; the list then marks no saved chat as the current one
    $('btn-chats-new').addEventListener('click', async () => {
      await newChat();
      refreshChats();
    });
    $('btn-explorer').addEventListener('click', () => setSidebar('files'));
    $('st-branch').addEventListener('click', (event) => { event.stopPropagation(); branchMenu('switch'); });
    window.addEventListener('focus', refreshDisk);
    document.addEventListener('click', closeMenu);
    document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeMenu(); });
    window.addEventListener('blur', closeMenu);
    $('btn-settings').addEventListener('click', openSettings);
    $('settings-close').addEventListener('click', closeSettings);
    $('settings-cancel').addEventListener('click', closeSettings);
    $('settings-save').addEventListener('click', saveSettings);
    $('key-save').addEventListener('click', saveKey);
    $('key-remove').addEventListener('click', removeKey);
    $('set-key').addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); saveKey(); } });
    $('model-refresh').addEventListener('click', () => loadModels(true));
    $('set-provider').addEventListener('change', changeProvider);
    $('provider-test').addEventListener('click', testConnection);
    $('provider-add-save').addEventListener('click', addProvider);
    $('tool-script').addEventListener('change', () => { $('tool-add').disabled = !$('tool-script').value; });
    $('tool-add').addEventListener('click', () => {
      const node = state.nodes.get($('tool-script').value);
      if (node) changeTool(node, $('tool-mode').value);
    });
    $('settings-tabs').addEventListener('click', (event) => {
      const button = event.target.closest('.sub-tab');
      if (button) setSettingsTab(button.dataset.pane);
    });
    $('settings-tabs').addEventListener('keydown', settingsTabKey);
    for (const slider of document.querySelectorAll('#settings input[type="range"]')) linkSlider(slider);
    returning.observe($('sent-lanes'));
    const defaults = {
      'default-table': ['table_on_open', (field) => field.value === 'table'],
      'default-freeze': ['freeze_first_column', (field) => field.checked],
      'default-font': ['file_font', (field) => field.value],
      'default-size': ['file_font_size', (field) => Math.round(Number(field.value))],
      'default-walkthrough': ['show_walkthrough', (field) => field.checked],
    };
    for (const [id, [name, read]] of Object.entries(defaults)) {
      $(id).addEventListener('change', () => saveDefault(name, read($(id))));
    }
    // a change in the two tabs that need Save keeps the buttons on every tab
    const changed = (event) => { if (event.target.closest('#settings-pane-model, #settings-pane-privacy') && !event.target.closest('#model-filters, #model-search')) settingsState.dirty = true; };
    $('settings').addEventListener('input', changed);
    $('settings').addEventListener('change', changed);
    $('model-list').addEventListener('click', changed);
    $('provider-remove').addEventListener('click', removeProvider);
    $('model-search').addEventListener('input', renderModelList);
    for (const id of ['model-maker', 'model-order']) $(id).addEventListener('change', renderModelList);
    $('set-model').addEventListener('input', () => { renderModelList(); renderEfforts($('set-effort').value); });
    $('settings').addEventListener('click', (event) => { if (event.target === $('settings')) closeSettings(); });
    $('settings').addEventListener('keydown', (event) => {
      if (event.key === 'Escape') closeSettings();
      else trapFocus($('settings').querySelector('.sheet'), event);
    });

    // the composer: Enter sends, Shift+Enter adds a line
    $('btn-forget').addEventListener('click', async () => {
      const result = await call('forget_findings');
      $('btn-forget').textContent = failed(result) ? 'Could not delete' : `Deleted (${result.forgotten})`;
    });
    $('btn-send').addEventListener('click', sendMessage);
    $('btn-stop').addEventListener('click', () => call('stop'));
    for (const [id, open] of [['btn-model', openModelMenu], ['btn-effort', openEffortMenu]]) {
      $(id).append(icon('chevron', 12));
      $(id).addEventListener('click', (event) => { event.stopPropagation(); open(); });
    }
    // an example question goes into the box, ready to send or edit
    // the starters of any chat, also the ones in a tab of their own
    document.addEventListener('click', (event) => {
      const starter = event.target.closest('.starter');
      if (starter) { setPrompt(starter.textContent); $('prompt').focus(); }
    });
    $('mode-select').addEventListener('change', async (event) => {
      failed(await call('permission', event.target.value));
      refreshAuto();
    });
    $('st-auto').addEventListener('click', async () => { await call('auto_allow', true); refreshAuto(); });

    // the command palette: its field filters the actions, and a click outside it closes it
    $('palette-input').addEventListener('input', () => { paletteIndex = 0; renderPalette(); });
    $('palette-input').addEventListener('keydown', paletteKey);
    $('palette').addEventListener('mousedown', (event) => { if (event.target === $('palette')) closePalette(); });
    $('palette').addEventListener('keydown', (event) => trapFocus($('palette').querySelector('.sheet'), event));

    // the keys of the window: palette, new chat, terminals and closing the open file
    document.addEventListener('keydown', (event) => {
      if (!(event.metaKey || event.ctrlKey)) return;
      const key = event.key.toLowerCase();
      if (key === 'p' && event.shiftKey) { event.preventDefault(); openPalette(); }
      // the size of the files; Ctrl with these keys belongs to the shell while a terminal has the keyboard
      else if (FILE_SIZE_KEYS[key] !== undefined && !event.altKey && (event.metaKey || !event.target.closest?.('.xterm'))) {
        event.preventDefault();
        resizeFile(FILE_SIZE_KEYS[key]);
      } else if (key === 'n' && !event.shiftKey) { event.preventDefault(); newChat(); }
      else if (key === 'm' && event.shiftKey) { event.preventDefault(); toggleMaximize(); }
      else if (key === '`') { event.preventDefault(); if (event.shiftKey) newTerminal(); else toggleTerminal(); }
      else if (key === 'w' && !event.shiftKey) {
        const group = focusedNode();
        if (group.active) { event.preventDefault(); closeKey(group.active); }
      }
    });
    $('btn-flow').addEventListener('click', async () => failed(await call('open_flow')));
    $('chats-archived').addEventListener('change', refreshChats);
    // the search waits for a pause in typing, so each key does not read every saved chat
    let chatSearchTimer = 0;
    $('chats-search').addEventListener('input', () => {
      clearTimeout(chatSearchTimer);
      chatSearchTimer = setTimeout(refreshChats, 200);
    });
    $('prompt').addEventListener('input', () => { suggestIndex = 0; updateSuggestions(); fitPrompt(); });
    // a new width wraps the text in another way
    let promptWidth = 0;
    new ResizeObserver(([entry]) => {
      if (entry.contentRect.width === promptWidth) return;
      promptWidth = entry.contentRect.width;
      requestAnimationFrame(fitPrompt);
    }).observe($('prompt'));
    $('prompt').addEventListener('blur', () => { $('cmd-suggest').hidden = true; });
    $('prompt').addEventListener('keydown', (event) => {
      // while the list is open, the arrows move in it, Tab or Enter take the entry, Escape closes it
      if (!$('cmd-suggest').hidden && suggestItems.length) {
        if (event.key === 'ArrowDown') { event.preventDefault(); moveSuggestion(1); return; }
        if (event.key === 'ArrowUp') { event.preventDefault(); moveSuggestion(-1); return; }
        if (event.key === 'Escape') { event.preventDefault(); $('cmd-suggest').hidden = true; return; }
        // a command typed in full is sent as it is; otherwise Enter or Tab completes the selected one
        const [chosen] = suggestItems[suggestIndex];
        const complete = $('prompt').value.trim() !== chosen;
        if ((event.key === 'Tab' || event.key === 'Enter') && !event.shiftKey && complete) {
          event.preventDefault();
          pickSuggestion(chosen);
          return;
        }
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        sendMessage();
      }
    });
  }

  /**
   * Start the app once the Python bridge is ready.
   */
  async function start() {
    // the bridge tells who we are and how the levels are called
    wire();
    const levels = await call('levels');
    if (!levels.error) for (const item of levels) LEVELS[item.level] = item;
    const info = await call('init');
    if (info.error) {
      addChat(errorCard(info.error));
      return;
    }
    state.project = info.project;
    showModel(info.model, info.effort, info.efforts);
    // the choices that survive a restart are kept by Python: the web view forgets its own storage
    const saved = await call('preferences');
    if (!saved.error) Object.assign(state.preferences, saved.preferences);
    state.table = state.preferences.table_on_open;
    const widths = await call('column_widths');
    if (!widths.error) state.widths = widths.widths;

    applyFileText();

    // draw the first screen
    renderStatus();
    renderWorkbench();
    termLoop();
    await loadTree();
    // the walkthrough opens at startup while some files are still automatic, unless "Show at startup" is off
    if (walkthrough.shouldOpen()) showView('welcome');
    // a tab of the walkthrough left open at the last quit comes back with the saved layout: with "Show at startup" off, it closes
    else if (walkthrough.isQuiet() && isShownView('welcome')) hideView('welcome');

    // without a key the first message fails: say so now, and where to put it
    const key = await call('api_key_status');
    if (!key.error && !key.set && key.needs_key) showNotice(`Add your ${key.provider} key to start a chat.`, { label: 'Add key', run: openSettings });

    // the keyboard starts where the work starts: the first button of the walkthrough, or else the tree
    const start = $('welcome-pane').querySelector('.primary-btn');
    if (isShownView('welcome') && start) start.focus();
    else $('tree').focus();
    await refreshSent();
    refreshGit();
    setInterval(refreshDisk, 10000);
    pollAnalysis();
  }

  // the bridge is injected after the page loads
  if (window.pywebview && window.pywebview.api) start();
  else window.addEventListener('pywebviewready', start);
})();
