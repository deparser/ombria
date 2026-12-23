/**
 * Ombria desktop app: the "Get started" walkthrough, a tab of the workbench like the walkthroughs of VSCode.
 *
 * On the left, the steps: one is open at a time, each has a check that fills when it is done. On the right, the slide
 * of the open step, where the work is done for real: the levels are assigned there, with the same call as the
 * explorer. The progress of the steps that change files comes from the tree itself; the others are remembered per
 * project in local storage.
 */

// where the steps that leave no trace in the tree are remembered
const STORE_KEY = 'ombria.walkthrough';
// a slide lists at most this many files, so a large project stays quick
const MAX_FILES = 200;

// when to choose each level: the advice of the walkthrough (the name and meaning come from Python)
const CHOOSE_WHEN = {
  1: 'Credentials, keys and anything the model must never read.',
  2: 'Tables and databases: the model learns their columns and counts, and works on the values with scripts that run here.',
  3: 'Documents, notes and code that contain names, IBANs or other personal data. The usual choice.',
  4: 'Public or fictional material, such as open source code or a sample, that needs no masking.',
};

/**
 * Build the walkthrough in its element.
 * @param {Object} host what the window lends: `el`, `h`, `clear`, `levels()`, `tree()`, `project()`,
 *   `setLevel(node, value)`, `openAsModel(path)`, `openFlow()`, `openChat()`, `showAtStartup()` and
 *   `setShowAtStartup(value)` (the choice "Show at startup", kept by Python because the web view forgets its storage)
 * @returns {{render: function(): void, shouldOpen: function(): boolean, isQuiet: function(): boolean}} the walkthrough
 */
export function createWalkthrough(host) {
  const { el, h, clear } = host;
  // the open step, and the folder shown by the slide of the folders ('' is the project)
  let current = null;
  let folder = '';
  // a change that waits for the user to confirm it (it makes files more visible), and the last one made, to undo it
  let pending = null;
  let last = null;

  // ---- what is remembered: per project, the steps marked done; for the whole app, whether to open at startup

  /**
   * Read whether the walkthrough is turned off for the whole app, so that it does not open at startup.
   * @returns {boolean} true when it is turned off
   */
  function isQuiet() {
    return !host.showAtStartup();
  }

  /**
   * Read what is remembered for this project.
   * @returns {Object} `done` (step ids) and `quiet` (true to not open with the folder, for every project)
   */
  function memory() {
    let all;
    try { all = JSON.parse(localStorage.getItem(STORE_KEY) || '{}') || {}; } catch (error) { all = {}; }
    return { done: [], ...(all[host.project()] || {}), quiet: isQuiet() };
  }

  /**
   * Change what is remembered: the steps of this project, and the choice that holds for every project (saved by
   * the window).
   * @param {function(Object): void} change edits the memory in place
   */
  function remember(change) {
    let all;
    try { all = JSON.parse(localStorage.getItem(STORE_KEY) || '{}') || {}; } catch (error) { all = {}; }
    const own = memory();
    const wasQuiet = own.quiet;
    change(own);
    all[host.project()] = { done: own.done };
    try { localStorage.setItem(STORE_KEY, JSON.stringify(all)); } catch (error) { /* keep it for this session only */ }
    // the choice for every project goes to the window only when it changed
    if (own.quiet !== wasQuiet) host.setShowAtStartup(!own.quiet);
  }

  /**
   * Mark a step done, or not done.
   * @param {string} id the step
   * @param {boolean} done true to mark it done
   */
  function mark(id, done) {
    remember((own) => {
      own.done = own.done.filter((item) => item !== id);
      if (done) own.done.push(id);
    });
  }

  // ---- what the tree says: which files have a level chosen by the user

  /**
   * Tell whether a file has a level the user chose, on itself or with a folder rule. Credential files count too:
   * their level cannot change.
   * @param {Object} node a file of the tree
   * @returns {boolean} true when it is catalogued
   */
  function catalogued(node) {
    return node.locked || node.source === 'manual';
  }

  /**
   * Collect the files of the tree and the folders with a rule.
   * @returns {{files: Array<Object>, open: Array<Object>, rules: number, folders: Array<Object>}} every file, the ones still
   *   automatic, the folders at the top, and
   *   how many folders have a rule
   */
  function survey() {
    const files = [];
    let rules = 0;
    // the folders at the top of the project: the step of the folders is done when each one has a rule
    const folders = ((host.tree() || {}).children || []).filter((child) => child.is_dir);
    (function walk(node) {
      for (const child of node.children || []) {
        if (child.is_dir) {
          if (child.has_rule) rules += 1;
          walk(child);
        } else files.push(child);
      }
    })(host.tree() || {});
    return { files, open: files.filter((node) => !catalogued(node)), rules, folders };
  }

  // ---- the steps: the text on the left, the slide on the right, and when each one is done

  const STEPS = [
    {
      id: 'levels',
      title: 'Learn the four levels',
      text: 'Every file has one level. The level is what the model sees of it, from nothing at all to the whole text.',
      done: () => false,
      action: { label: 'Got it', run: () => finish('levels') },
      slide: levelsSlide,
    },
    {
      id: 'folders',
      title: 'Give each folder a level',
      text: 'A rule on a folder gives its level to every file inside it, so one choice covers many files. A file with '
        + 'its own level keeps it, and credential files stay hidden whatever you choose.',
      done: (facts) => facts.folders.length > 0 && facts.folders.every((item) => item.has_rule || item.locked),
      action: { label: 'Next', run: () => finish('folders') },
      slide: foldersSlide,
    },
    {
      id: 'files',
      title: 'Review the files left automatic',
      text: 'These files still have the level Ombria gave them from their type. Choose a level for each one: '
        + 'choosing the level it already has confirms it.',
      done: (facts) => facts.files.length > 0 && facts.open.length === 0,
      action: { label: 'Next', run: () => finish('files') },
      slide: filesSlide,
    },
    {
      id: 'see',
      title: 'Check what the model sees',
      text: 'Open a file as it would leave this computer: masked values are shown as placeholders. The Flow window '
        + 'shows the same live, while you chat.',
      done: () => false,
      action: { label: 'Open a file as the model sees it', run: () => { openSample(); finish('see'); } },
      slide: seeSlide,
    },
    {
      id: 'ask',
      title: 'Ask your first question',
      text: 'Each file reaches the model only as its level allows. You can change a level at any time, from the '
        + 'explorer or from here.',
      done: () => false,
      action: { label: 'Open the chat', run: () => { host.openChat(); finish('ask'); } },
      slide: askSlide,
    },
  ];

  /**
   * Tell whether a step is done: by the tree, or marked by the user.
   * @param {Object} step the step
   * @param {Object} facts the survey of the tree
   * @returns {boolean} true when it is done
   */
  function isDone(step, facts) {
    return step.done(facts) || memory().done.includes(step.id);
  }

  /**
   * Mark a step done and open the next one that is not.
   * @param {string} id the step
   */
  function finish(id) {
    mark(id, true);
    const facts = survey();
    const after = STEPS.slice(STEPS.findIndex((step) => step.id === id) + 1);
    current = (after.find((step) => !isDone(step, facts)) || after[0] || STEPS[STEPS.length - 1]).id;
    render();
  }

  // ---- the slides

  /**
   * The four levels, each with what it means and when to choose it.
   * @returns {HTMLElement} the slide
   */
  function levelsSlide() {
    const levels = host.levels();
    return h('div', { class: 'wt-levels' }, [1, 2, 3, 4].map((level) => h('div', { class: `wt-level lv${level}` }, [
      h('div', { class: 'wt-level-name' }, [
        h('span', { class: 'num', text: String(level) }), h('span', { text: (levels[level] || {}).name || '' }),
      ]),
      h('p', { text: (levels[level] || {}).meaning || '' }),
      h('p', { class: 'wt-when', text: `Choose it for: ${CHOOSE_WHEN[level]}` }),
    ])));
  }

  /**
   * One row of level buttons for a file or folder: 1 to 4, plus the button that removes the choice.
   * @param {Object} node the file or folder
   * @param {number|null} chosen the level chosen by the user, or null
   * @param {number|null} automatic the level given by the type when nothing is chosen, highlighted in its color
   * @returns {HTMLElement} the buttons
   */
  function levelButtons(node, chosen, automatic) {
    const levels = host.levels();
    const buttons = [1, 2, 3, 4].map((level) => h('button', {
      type: 'button',
      class: `wt-pick lv${level}${level === chosen ? ' active' : ''}${chosen === null && level === automatic ? ' auto' : ''}`,
      title: `${level} ${(levels[level] || {}).name || ''}\n${(levels[level] || {}).meaning || ''}`,
      'aria-label': `Level ${level} ${(levels[level] || {}).name || ''}`,
      'aria-pressed': String(level === chosen),
      on: { click: () => request(node, level, chosen) },
      ...(node.locked ? { disabled: 'disabled' } : {}),
    }, [String(level)]));
    // a folder rule can be removed here, so every folder row keeps the same width; a file goes back to automatic
    // from the explorer
    if (node.is_dir) {
      buttons.push(h('button', {
        type: 'button', class: 'wt-pick wt-clear', title: chosen === null ? 'This folder has no rule' : 'Remove the rule of this folder',
        on: { click: () => apply(node, 'auto', chosen) },
        ...(chosen === null || node.locked ? { disabled: 'disabled' } : {}),
      }, ['No rule']));
    }
    return h('div', { class: 'wt-picks', role: 'group' }, buttons);
  }

  /**
   * The files a level would make more visible to the model: files below a folder that get a level above the one they
   * have now, without a level of their own and not locked.
   * @param {Object} node the folder or file
   * @param {number} value the level to give
   * @returns {Array<Object>} the files that would be shown more than they are now
   */
  function exposed(node, value) {
    // a file keeps its level when it has a rule of its own, or one on a folder deeper than this one; the rule that this
    // change replaces (`folder/**`), and no rule at all, both leave the file to the new level
    const own = node.is_dir ? `${node.path}/**` : '';
    const keeps = (item) => item.source === 'manual' && item.rule
      && (!item.rule.endsWith('/**') || (item.rule !== own && item.rule.startsWith(node.path) && item.rule.length > own.length));
    const found = [];
    (function walk(item) {
      if (item.is_dir) for (const child of item.children || []) walk(child);
      else if (!item.locked && !keeps(item) && item.level < value) found.push(item);
    })(node);
    return found;
  }

  /**
   * Ask for a level. A change that shows more files to the model waits for a confirmation, naming some of the files;
   * any other change is made at once.
   * @param {Object} node the file or folder
   * @param {number} value the level
   * @param {number|null} chosen the level the user had chosen before, or null
   */
  function request(node, value, chosen) {
    const files = exposed(node, value);
    if (node.is_dir && files.length) {
      pending = { node, value, chosen, files };
      render();
      return;
    }
    apply(node, value, chosen);
  }

  /**
   * Make the change and remember how to undo it.
   * @param {Object} node the file or folder
   * @param {number|string} value 1 to 4, or `auto`
   * @param {number|null} chosen the level chosen before, or null
   */
  function apply(node, value, chosen) {
    pending = null;
    last = { node, value, previous: chosen === null ? 'auto' : chosen };
    host.setLevel(node, value);
  }

  /**
   * The bar of the slide that asks for a confirmation, or says what was just changed and offers to undo it.
   * @returns {HTMLElement|string} the bar, or an empty string when there is nothing to say
   */
  function noticeBar() {
    const levels = host.levels();
    const name = (value) => (value === 'auto' ? 'no rule' : `${value} ${(levels[value] || {}).name || ''}`);
    if (pending) {
      // some of the names, so the user sees what would change, and the count of the rest
      const shown = pending.files.slice(0, 3).map((file) => file.path).join(', ');
      const more = pending.files.length > 3 ? ` and ${pending.files.length - 3} more` : '';
      return h('div', { class: `wt-bar-note lv${pending.value}`, role: 'alert' }, [
        h('span', { text: `${pending.files.length} file${pending.files.length === 1 ? '' : 's'} would be shown more than now (${shown}${more}).` }),
        h('button', { type: 'button', class: 'primary-btn', text: `Set ${name(pending.value)}`, on: { click: () => apply(pending.node, pending.value, pending.chosen) } }),
        h('button', { type: 'button', class: 'ghost-btn', text: 'Cancel', on: { click: () => { pending = null; render(); } } }),
      ]);
    }
    if (last) {
      const label = last.node.is_dir ? `${last.node.path}/` : last.node.path;
      return h('div', { class: 'wt-bar-note', role: 'status' }, [
        h('span', { text: `${label}: ${name(last.value)}.` }),
        h('button', { type: 'button', class: 'ghost-btn', text: 'Undo', on: { click: () => { const undo = last; last = null; host.setLevel(undo.node, undo.previous); } } }),
      ]);
    }
    return '';
  }

  /**
   * One line that names the four levels with their colors, so the buttons and the bars can be read at a glance.
   * @returns {HTMLElement} the legend
   */
  function legend() {
    const levels = host.levels();
    return h('div', { class: 'wt-legend', 'aria-label': 'Levels' }, [1, 2, 3, 4].map((level) => h('span', {
      class: `lv${level}`, title: (levels[level] || {}).meaning || '',
    }, [h('i'), `${level} ${(levels[level] || {}).name || ''}`])));
  }

  /**
   * A thin bar with the share of each level among the files below a folder.
   * @param {Object} node the folder
   * @returns {HTMLElement} the bar, with the counts in its tooltip
   */
  function levelBar(node) {
    const counts = { 1: 0, 2: 0, 3: 0, 4: 0 };
    (function walk(item) {
      for (const child of item.children || []) {
        if (child.is_dir) walk(child);
        else counts[child.level] += 1;
      }
    })(node);
    const total = counts[1] + counts[2] + counts[3] + counts[4];
    const levels = host.levels();
    return h('div', {
      class: 'wt-bar', title: [1, 2, 3, 4].map((level) => `${(levels[level] || {}).name || level}: ${counts[level]}`).join('\n'),
    }, total ? [1, 2, 3, 4].filter((level) => counts[level]).map((level) => h('span', {
      class: `lv${level}`, style: `flex-grow:${counts[level]}`,
    })) : [h('span', { class: 'wt-bar-empty' })]);
  }

  /**
   * The folders inside the shown folder, each with its files per level and its rule; a click on a name goes inside.
   * @returns {HTMLElement} the slide
   */
  function foldersSlide() {
    // find the shown folder; when it is gone, go back to the project
    let shown = host.tree() || { children: [] };
    for (const part of folder ? folder.split('/') : []) {
      const next = (shown.children || []).find((child) => child.is_dir && child.name === part);
      if (!next) { folder = ''; shown = host.tree() || { children: [] }; break; }
      shown = next;
    }

    // the path, each part clickable to go back up
    const crumbs = [h('button', { type: 'button', class: 'wt-crumb', text: host.project(), on: { click: () => { folder = ''; render(); } } })];
    let path = '';
    for (const part of folder ? folder.split('/') : []) {
      path = path ? `${path}/${part}` : part;
      const target = path;
      crumbs.push(h('span', { class: 'wt-sep', text: '/' }));
      crumbs.push(h('button', { type: 'button', class: 'wt-crumb', text: part, on: { click: () => { folder = target; render(); } } }));
    }

    // one row per folder; the files directly here are left to the next step
    const folders = (shown.children || []).filter((child) => child.is_dir);
    const loose = (shown.children || []).filter((child) => !child.is_dir).length;
    const rows = folders.map((child) => h('div', { class: 'wt-row' }, [
      h('button', {
        type: 'button', class: 'wt-name', title: child.locked ? 'Secrets folder: always hidden' : 'Show the folders inside',
        on: { click: () => { if (!child.locked) { folder = child.path; render(); } } },
      }, [h('span', { text: `${child.name}/` })]),
      levelBar(child),
      levelButtons(child, child.has_rule ? child.rule_level : null, null),
    ]));
    return h('div', { class: 'wt-folders' }, [
      noticeBar(),
      legend(),
      h('nav', { class: 'wt-crumbs', 'aria-label': 'Folder' }, crumbs),
      rows.length ? h('div', { class: 'wt-rows' }, rows) : h('p', { class: 'wt-note', text: 'No folders here.' }),
      loose ? h('p', { class: 'wt-note', text: `${loose} file${loose === 1 ? '' : 's'} directly in this folder: you set them in the next step.` }) : '',
    ]);
  }

  /**
   * The files that are still automatic, the safest first, each with its level buttons.
   * @returns {HTMLElement} the slide
   */
  function filesSlide() {
    const { open } = survey();
    if (!open.length) {
      return h('div', { class: 'wt-empty' }, [
        noticeBar(),
        h('p', { class: 'wt-big', text: 'Every file has a level you chose.' }),
        h('p', { class: 'wt-note', text: 'New files start automatic again: come back here when the folder grows.' }),
      ]);
    }
    const sorted = [...open].sort((a, b) => a.level - b.level || a.path.localeCompare(b.path));
    const rows = sorted.slice(0, MAX_FILES).map((node) => {
      const slash = node.path.lastIndexOf('/');
      return h('div', { class: 'wt-row' }, [
        h('button', {
          type: 'button', class: 'wt-name', title: 'Open it as the model sees it', on: { click: () => host.openAsModel(node.path) },
        }, [
          // the file name first and the folder dimmed after it, so a cut path loses the folder and keeps the name
          h('span', { text: node.path.slice(slash + 1) }),
          h('span', { class: 'wt-dir', text: slash < 0 ? '' : `  ${node.path.slice(0, slash + 1)}` }),
        ]),
        levelButtons(node, null, node.level),
      ]);
    });
    return h('div', { class: 'wt-files' }, [
      noticeBar(),
      legend(),
      h('p', { class: 'wt-note', text: `${open.length} file${open.length === 1 ? '' : 's'} left. The highlighted level is the one it has now.` }),
      h('div', { class: 'wt-rows' }, rows),
      open.length > MAX_FILES ? h('p', { class: 'wt-note', text: `And ${open.length - MAX_FILES} more: a folder rule covers them faster.` }) : '',
    ]);
  }

  /**
   * What leaves this computer: the file as the model sees it, and the Flow window.
   * @returns {HTMLElement} the slide
   */
  function seeSlide() {
    return h('div', { class: 'wt-empty' }, [
      h('p', { class: 'wt-big', text: 'Nothing leaves until you send a message.' }),
      h('p', { class: 'wt-note', text: 'In any file, the "As the model sees it" button shows the text after masking.' }),
      h('div', { class: 'wt-actions' }, [
        h('button', { type: 'button', class: 'ghost-btn', text: 'Open the Flow window', on: { click: () => { host.openFlow(); mark('see', true); render(); } } }),
      ]),
    ]);
  }

  /**
   * The last step: what to ask.
   * @returns {HTMLElement} the slide
   */
  function askSlide() {
    const { files, open } = survey();
    return h('div', { class: 'wt-empty' }, [
      h('p', { class: 'wt-big', text: `${files.length - open.length} of ${files.length} files have a level you chose.` }),
      h('p', { class: 'wt-note', text: 'Ask, for example: "Which files are hidden from you?" The answer shows what the model can see.' }),
    ]);
  }

  /**
   * Open a file that is sent masked, as the model sees it, so the masking is visible at once.
   */
  function openSample() {
    const { files } = survey();
    const sample = files.find((node) => node.level === 3) || files.find((node) => node.level === 4);
    if (sample) host.openAsModel(sample.path);
    else host.openFlow();
  }

  // ---- drawing

  /**
   * Draw the walkthrough again, from the tree and what is remembered.
   */
  function render() {
    const facts = survey();
    const done = STEPS.map((step) => isDone(step, facts));
    if (!STEPS.some((step) => step.id === current)) current = (STEPS.find((step, index) => !done[index]) || STEPS[0]).id;
    const step = STEPS.find((item) => item.id === current);
    const chosen = facts.files.length - facts.open.length;
    const share = facts.files.length ? Math.round((chosen / facts.files.length) * 100) : 0;

    // the head: the title and the two kinds of progress, files and steps
    const head = h('header', { class: 'wt-head' }, [
      h('h1', { text: 'Get started: classify your files' }),
      h('p', { class: 'wt-lead', text: 'Choose what the model may see of each file before you ask anything. Nothing has been sent yet.' }),
      h('div', { class: 'wt-progress' }, [
        h('div', { class: 'wt-track', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(share) }, [
          h('span', { style: `width:${share}%` }),
        ]),
        h('span', { text: `${chosen} of ${facts.files.length} files classified · ${done.filter(Boolean).length} of ${STEPS.length} steps done` }),
      ]),
    ]);

    // the steps: the open one shows its text and its button
    const list = h('ol', { class: 'wt-steps' }, STEPS.map((item, index) => {
      const open = item.id === current;
      return h('li', { class: `wt-step${open ? ' open' : ''}${done[index] ? ' done' : ''}` }, [
        h('button', {
          type: 'button', class: 'wt-check', 'aria-pressed': String(done[index]),
          'aria-label': done[index] ? `Mark "${item.title}" as not done` : `Mark "${item.title}" as done`,
          on: { click: () => { mark(item.id, !done[index]); render(); } },
        }),
        h('div', { class: 'wt-step-body' }, [
          h('button', {
            type: 'button', class: 'wt-step-title', 'aria-expanded': String(open), text: item.title,
            on: { click: () => { current = item.id; pending = null; last = null; render(); el.querySelector('.wt-slide')?.scrollIntoView({ block: 'nearest' }); } },
          }),
          open ? h('p', { text: item.text }) : '',
          open ? h('button', { type: 'button', class: 'primary-btn', text: item.action.label, on: { click: item.action.run } }) : '',
        ]),
      ]);
    }));

    // the foot: whether the tab opens at startup, for every project
    const quiet = memory().quiet;
    const foot = h('label', { class: 'wt-foot' }, [
      h('input', {
        type: 'checkbox', ...(quiet ? {} : { checked: 'checked' }),
        on: { change: (event) => remember((own) => { own.quiet = !event.target.checked; }) },
      }),
      'Show at startup',
    ]);

    clear(el);
    el.append(head, h('div', { class: 'wt-main' }, [
      h('div', { class: 'wt-side' }, [list, foot]),
      h('section', { class: 'wt-slide', 'aria-label': step.title }, [step.slide()]),
    ]));
  }

  /**
   * Tell whether the walkthrough should open at startup: some files are still automatic and the user did not turn
   * "Show at startup" off, which holds for every project until the user turns it on again.
   * @returns {boolean} true to open it
   */
  function shouldOpen() {
    return !memory().quiet && survey().open.length > 0;
  }

  return { render, shouldOpen, isQuiet };
}
