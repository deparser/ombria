/**
 * The table view: a csv, a tsv or a workbook shown as a spreadsheet, with its real values.
 *
 * It draws what Python read (`table_view`) and turns what the user does into changes for `edit_table`: cells, rows,
 * columns and order. The changes are kept, undone and saved by the window; this module holds only what is on screen:
 * the selection, the cell being written and the frozen rows and columns. Nothing here reaches the model.
 *
 * Rows and columns are counted from 0 among the data shown. Python also counts the header, so `fileRow` converts.
 */
import { closeFloatingMenu, h, icon, showFloatingMenu } from './widgets.js';

// where the frozen rows and columns of each table are remembered; they are a way to look at it, not part of the file
const FREEZE_KEY = 'ombria.freeze';
// the types of column whose cells are aligned to the right, as numbers
const NUMBER_TYPES = new Set(['integer', 'number']);
// how many rows Page Up and Page Down move
const PAGE_ROWS = 20;
// how narrow and how wide a column can be dragged, in pixels; Python has the same limits
const MIN_WIDTH = 40;
const MAX_WIDTH = 1600;

/**
 * Say a count with its word.
 * @param {number} count how many
 * @param {string} word the singular word
 * @returns {string} such as `1 row` or `3 rows`
 */
function plural(count, word) {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

/**
 * Write cells as the clipboard text that spreadsheets exchange: tabs between cells, lines between rows.
 * @param {Array<Array<string>>} rows the cells
 * @returns {string} the text
 */
export function toClipboard(rows) {
  // a cell with a tab, a line or a quote is quoted
  const quote = (cell) => (/[\t\n\r"]/.test(cell) ? `"${cell.replaceAll('"', '""')}"` : cell);
  return rows.map((row) => row.map(quote).join('\t')).join('\n');
}

/**
 * Read the clipboard text of a spreadsheet.
 * @param {string} text the text
 * @returns {Array<Array<string>>} the cells, at least one
 */
export function fromClipboard(text) {
  // a quote opens a quoted cell only at its start, where tabs and lines are plain characters
  const rows = [[]];
  let cell = '';
  let quoted = false;
  let fresh = true;
  const source = text.replace(/\r\n?/g, '\n').replace(/\n$/, '');
  for (let at = 0; at < source.length; at += 1) {
    const char = source[at];
    if (quoted) {
      if (char !== '"') cell += char;
      else if (source[at + 1] === '"') { cell += '"'; at += 1; } else quoted = false;
    } else if (char === '"' && fresh) { quoted = true; fresh = false; } else if (char === '\t' || char === '\n') {
      rows[rows.length - 1].push(cell);
      if (char === '\n') rows.push([]);
      cell = '';
      fresh = true;
    } else { cell += char; fresh = false; }
  }
  rows[rows.length - 1].push(cell);
  return rows;
}

/**
 * Create the table view of a group.
 * @param {HTMLElement} el where it is drawn
 * @param {Object} actions what the window does, each with the file first: `edit(path, change)`, which returns a promise
 *   of whether the table changed, `step(path, name)` and `canStep(path, name)` for `undo` and `redo`; and
 *   `refuse(message)`, which shows why nothing happened; then `freezeFirstColumn()`, the default for a table, and
 *   `widths(table)` and `setWidths(table, widths)` for the column widths chosen by the user
 * @returns {Object} `show(path, view)`, `note(text, button)`, `shown()`, `commit()` and `focus()`
 */
export function createTableView(el, actions) {
  // what is on screen: the file, the answer of Python and the sheet of each workbook
  let path = '';
  let view = null;
  let sheet = null;
  let grid = null;
  const sheets = new Map();

  // the selection goes from `row, col` to `toRow, toCol`; `kind` tells whole rows and whole columns from cells
  let selection = null;
  const selections = new Map();
  let painted = [];
  let dragging = '';
  // the cell being written: `row` (-1 for the name of a column), `col`, its field and the text it had
  let editing = null;

  const bar = h('div', { class: 'table-bar' });
  const scroll = h('div', { class: 'table-scroll' });
  // the keyboard stays in a hidden field, so the browser sends copy, cut and paste here
  const keys = h('textarea', { class: 'table-keys', rows: '1', 'aria-label': 'Table: arrows move, Enter edits a cell, Delete clears it' });
  const position = h('span', { class: 'table-position', role: 'status' });

  // ---------------------------------------------------------------- positions

  /** @returns {number} how many columns are shown: a row longer than the header keeps its extra cells */
  const width = () => sheet.width;
  /** @returns {string} the name of the shown table among all the tables */
  const place = () => `${path}\n${sheet.name}`;
  /** @returns {number} the position of a data row among the rows of the file, header included */
  const fileRow = (row) => row + (sheet.header ? 1 : 0);
  /** @returns {string} the text of a cell */
  const textAt = (row, col) => sheet.rows[row]?.[col] ?? '';
  /** @returns {HTMLElement|undefined} the element of a cell, or of the name of a column for row -1 */
  const cellAt = (row, col) => (row < 0 ? grid.tHead.rows[0] : grid.tBodies[0].rows[row])?.cells[col + 1];

  /**
   * The selected block.
   * @returns {Object} `top`, `bottom`, `left`, `right` (all included), `rows` and `cols`, the counts
   */
  function block() {
    const top = Math.min(selection.row, selection.toRow);
    const bottom = Math.min(Math.max(selection.row, selection.toRow), sheet.rows.length - 1);
    const left = Math.min(selection.col, selection.toCol);
    const right = Math.max(selection.col, selection.toCol);
    return { top, bottom, left, right, rows: Math.max(0, bottom - top + 1), cols: right - left + 1 };
  }

  // ---------------------------------------------------------------- selection

  /**
   * Select cells, inside the table, and show the last one.
   * @param {Object} next `row`, `col` and, for a block, `toRow`, `toCol` and `kind` (`cells`, `rows` or `cols`)
   * @param {boolean} reveal whether to scroll to it
   */
  function select(next, reveal = true) {
    // keep both ends inside the table
    const inRows = (row) => Math.max(0, Math.min(row, sheet.rows.length - 1));
    const inCols = (col) => Math.max(0, Math.min(col, width() - 1));
    const { row, col, toRow = row, toCol = col, kind = 'cells' } = next;
    selection = { row: inRows(row), col: inCols(col), toRow: inRows(toRow), toCol: inCols(toCol), kind };
    selections.set(place(), selection);

    // mark the cells, the numbers of their rows and the names of their columns
    for (const cell of painted) cell.classList.remove('selected', 'current', 'marked');
    painted = [];
    const mark = (cell, name) => { if (cell) { cell.classList.add(name); painted.push(cell); } };
    const area = block();
    for (let line = area.top; line <= area.bottom; line += 1) {
      mark(cellAt(line, -1), 'marked');
      for (let at = area.left; at <= area.right; at += 1) mark(cellAt(line, at), 'selected');
    }
    for (let at = area.left; at <= area.right; at += 1) mark(cellAt(-1, at), 'marked');
    mark(cellAt(selection.row, selection.col), 'current');

    // say where the selection is, and bring its moving end in sight
    const name = sheet.columns[selection.col]?.name || `column ${selection.col + 1}`;
    position.textContent = area.rows * area.cols > 1
      ? `${plural(area.rows, 'row')} × ${plural(area.cols, 'column')}` : `Row ${selection.row + 1}, ${name}`;
    if (reveal) revealCell(selection.toRow, selection.toCol);
  }

  /**
   * Scroll just enough to show a cell that the header or the frozen cells would cover.
   * @param {number} row the row
   * @param {number} col the column
   */
  function revealCell(row, col) {
    const cell = cellAt(row, col);
    if (!cell) return;
    const box = cell.getBoundingClientRect();
    const frame = scroll.getBoundingClientRect();

    // a frozen cell is always in sight on its own side
    const frozen = freezeOf();
    const top = cellAt(frozen.rows - 1, -1).getBoundingClientRect().bottom;
    const left = cellAt(-1, frozen.cols - 1).getBoundingClientRect().right;
    if (row >= frozen.rows) {
      if (box.top < top) scroll.scrollTop -= top - box.top;
      else if (box.bottom > frame.top + scroll.clientHeight) scroll.scrollTop += box.bottom - frame.top - scroll.clientHeight;
    }
    if (col >= frozen.cols) {
      if (box.left < left) scroll.scrollLeft -= left - box.left;
      else if (box.right > frame.left + scroll.clientWidth) scroll.scrollLeft += Math.min(box.right - frame.left - scroll.clientWidth, box.left - left);
    }
  }

  /**
   * Select whole rows or whole columns.
   * @param {string} kind `rows` or `cols`
   * @param {number} from the first one
   * @param {number} to the last one
   */
  function selectLines(kind, from, to) {
    const last = { row: sheet.rows.length - 1, col: width() - 1 };
    if (kind === 'rows') select({ row: from, toRow: to, col: 0, toCol: last.col, kind }, false);
    else select({ row: 0, toRow: last.row, col: from, toCol: to, kind }, false);
  }

  // ---------------------------------------------------------------- frozen rows and columns

  /**
   * Read the frozen rows and columns of every table.
   * @returns {Object} `{rows, cols}` by table
   */
  function allFreezes() {
    try { return JSON.parse(localStorage.getItem(FREEZE_KEY) || '{}') || {}; } catch (error) { return {}; }
  }

  let freezes = allFreezes();

  /**
   * The frozen part of the shown table.
   * @returns {{rows: number, cols: number}} how many rows and columns stay in sight, never more than there are
   */
  function freezeOf() {
    const saved = freezes[place()] || { cols: actions.freezeFirstColumn() ? 1 : 0 };
    return { rows: Math.min(saved.rows || 0, sheet.rows.length), cols: Math.min(saved.cols || 0, width()) };
  }

  /**
   * Freeze the first rows and columns of the shown table, and remember it on this computer.
   * @param {{rows: number, cols: number}} next how many of each
   */
  function freeze(next) {
    // the tables of the other groups may have changed the list meanwhile
    freezes = allFreezes();
    // nothing frozen is a choice too, which wins over the default
    freezes[place()] = next;
    try { localStorage.setItem(FREEZE_KEY, JSON.stringify(freezes)); } catch (error) { /* keep it in memory */ }
    placeFrozen();
    drawBar();
  }

  /**
   * Fix the frozen cells at the distance that the header, the row numbers and the frozen cells before them take.
   */
  function placeFrozen() {
    // forget the previous ones; a hidden table has no sizes, and is placed again when it is shown
    if (!grid || !grid.offsetWidth) return;
    for (const cell of grid.querySelectorAll('.frozen-row, .frozen-col')) {
      cell.classList.remove('frozen-row', 'frozen-col', 'frozen-last-row', 'frozen-last-col');
      cell.style.top = '';
      cell.style.left = '';
    }
    const { rows, cols } = freezeOf();
    const lines = [...grid.tBodies[0].rows];

    // read every size first, then write, so the browser computes the layout once
    const names = [...grid.tHead.rows[0].cells];
    const lefts = [0];
    for (let col = 0; col <= cols; col += 1) lefts.push(lefts[col] + names[col].getBoundingClientRect().width);
    const tops = [grid.tHead.getBoundingClientRect().height];
    for (let row = 0; row < rows; row += 1) tops.push(tops[row] + lines[row].getBoundingClientRect().height);

    // the columns, in the header and in every row
    for (const line of [grid.tHead.rows[0], ...lines]) {
      for (let col = 1; col <= cols; col += 1) {
        line.cells[col].classList.add('frozen-col');
        line.cells[col].classList.toggle('frozen-last-col', col === cols);
        line.cells[col].style.left = `${lefts[col]}px`;
      }
    }
    // the rows, with their numbers
    lines.slice(0, rows).forEach((line, row) => {
      for (const cell of line.cells) {
        cell.classList.add('frozen-row');
        cell.classList.toggle('frozen-last-row', row === rows - 1);
        cell.style.top = `${tops[row]}px`;
      }
    });
  }

  // ---------------------------------------------------------------- column widths

  /** @returns {string} the name under which the width of a column is kept: it follows the column when others move */
  const widthKey = (col) => sheet.columns[col]?.name || `#${col}`;

  /**
   * Draw a column with a width, or with the one of its content.
   * @param {number} col the column
   * @param {number} [size] the width in pixels
   */
  function sizeColumn(col, size) {
    const value = size ? `${size}px` : '';
    for (const line of grid.rows) {
      const { style } = line.cells[col + 1];
      style.width = value;
      style.minWidth = value;
      style.maxWidth = value;
    }
  }

  /**
   * Keep the width of a column, or forget it.
   * @param {number} col the column
   * @param {number} [size] the width in pixels; without it the column fits its content again
   */
  function saveWidth(col, size) {
    const widths = { ...actions.widths(place()) };
    if (size) widths[widthKey(col)] = size;
    else delete widths[widthKey(col)];
    actions.setWidths(place(), widths);
    sizeColumn(col, size);
    placeFrozen();
  }

  /** Let every column of the shown table fit its content again. */
  function resetWidths() {
    actions.setWidths(place(), {});
    for (let col = 0; col < width(); col += 1) sizeColumn(col);
    placeFrozen();
  }

  /**
   * Follow the pointer that drags the right edge of a column, and keep the width it has when released.
   * @param {MouseEvent} event the press on the edge
   */
  function dragWidth(event) {
    // the press does not select the column
    event.preventDefault();
    event.stopPropagation();
    if (event.button !== 0) return;
    const head = event.target.closest('th');
    const col = head.cellIndex - 1;
    const from = event.clientX;
    const start = head.getBoundingClientRect().width;
    let size = 0;
    const move = (next) => {
      size = Math.round(Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, start + next.clientX - from)));
      sizeColumn(col, size);
      placeFrozen();
    };
    const up = () => {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', up);
      // a press without a move changes nothing
      if (size && head.isConnected) saveWidth(col, size);
    };
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', up);
  }

  /** @returns {Array<Object>} the entries about the widths, which work on a read-only table too */
  function widthItems() {
    const widths = actions.widths(place());
    return [
      { label: `Fit “${columnName()}” to its content`, run: () => saveWidth(selection.col), off: !widths[widthKey(selection.col)] },
      { label: 'Reset all column widths', run: resetWidths, off: !Object.keys(widths).length },
    ];
  }

  // the sizes change with the fonts, the zoom and the cell being written
  const watcher = new ResizeObserver(placeFrozen);

  // ---------------------------------------------------------------- changes

  /**
   * Make a change, unless the table is read-only.
   * @param {Object} edit the change, without its sheet
   * @param {Object} [next] the selection to have after it
   */
  async function change(edit, next) {
    if (view.read_only) {
      actions.refuse(`this table is read-only: ${view.read_only}`);
      return;
    }
    // the window may show another table when the answer arrives
    const file = path;
    const changed = await actions.edit(file, sheet.name ? { ...edit, sheet: sheet.name } : edit);
    if (changed && next && view && path === file) select(next);
  }

  /**
   * Insert empty rows, as many as the selected ones.
   * @param {boolean} below after the selection, or before it
   */
  function insertRows(below) {
    const area = block();
    const at = area.rows ? (below ? area.bottom + 1 : area.top) : 0;
    change({ action: 'insert_rows', at: fileRow(at), count: area.rows || 1 },
      { row: at, toRow: at + Math.max(area.rows, 1) - 1, col: 0, toCol: width() - 1, kind: 'rows' });
  }

  /**
   * Insert empty columns, as many as the selected ones.
   * @param {boolean} after on the right of the selection, or on its left
   */
  function insertCols(after) {
    const area = block();
    const at = width() ? (after ? area.right + 1 : area.left) : 0;
    change({ action: 'insert_columns', at, count: area.cols },
      { row: 0, toRow: sheet.rows.length - 1, col: at, toCol: at + area.cols - 1, kind: 'cols' });
  }

  /** Delete the selected rows. */
  function deleteRows() {
    const area = block();
    change({ action: 'delete_rows', at: fileRow(area.top), count: area.rows }, { row: area.top, col: area.left });
  }

  /** Delete the selected columns. */
  function deleteCols() {
    const area = block();
    change({ action: 'delete_columns', at: area.left, count: area.cols }, { row: area.top, col: area.left });
  }

  /**
   * Write a block of cells from the top left corner of the selection.
   * @param {Array<Array<string>>} values the cells
   */
  function fill(values) {
    const area = block();
    change({ action: 'set', row: fileRow(area.top), column: area.left, values });
  }

  /** Empty the selected cells; a whole column is emptied also below the rows shown. */
  function clearCells() {
    const area = block();
    const rows = selection.kind === 'cols' ? sheet.row_count : area.rows;
    if (rows) fill(Array.from({ length: rows }, () => Array(area.cols).fill('')));
  }

  /**
   * Sort the whole table by the column of the selection.
   * @param {boolean} descending from the last to the first
   */
  function sort(descending) {
    change({ action: 'sort', column: selection.col, descending });
  }

  // ---------------------------------------------------------------- writing in a cell

  /**
   * Start writing in a cell, or in the name of a column.
   * @param {number} row the row, -1 for the name of the column
   * @param {number} col the column
   * @param {string} [text] the text to start from, in place of the one of the cell
   */
  function startEdit(row, col, text) {
    // the names can be written only when the file has a row for them
    if (view.read_only) {
      actions.refuse(`this table is read-only: ${view.read_only}`);
      return;
    }
    const cell = cellAt(row, col);
    if (!cell || (row < 0 && !sheet.header)) return;
    if (editing) finishEdit(true);

    // a text area, because a cell may hold several lines; it compares with the text as the area gives it back
    const before = (row < 0 ? sheet.columns[col]?.name ?? '' : textAt(row, col)).replace(/\r\n?/g, '\n');
    const field = h('textarea', { class: 'table-input', rows: String(before.split('\n').length), spellcheck: 'false',
      'aria-label': row < 0 ? 'Name of the column' : `Row ${row + 1}, ${sheet.columns[col]?.name || `column ${col + 1}`}` });
    field.value = text ?? before;
    field.addEventListener('keydown', editKey);
    field.addEventListener('blur', () => { if (editing?.field === field) finishEdit(true); });
    editing = { row, col, field, before, children: [...cell.childNodes] };
    cell.classList.add('editing');
    cell.replaceChildren(field);
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
  }

  /**
   * Stop writing in a cell.
   * @param {boolean} keep whether the text is kept
   */
  function finishEdit(keep) {
    // the cell gets back what it showed; the new text arrives with the changed table
    const { row, col, field, before, children } = editing;
    editing = null;
    const cell = field.closest('td, th');
    const text = field.value;
    cell.classList.remove('editing');
    cell.replaceChildren(...children);
    if (!keep || text === before) return;
    cell.classList.add('waiting');
    change({ action: 'set', row: row < 0 ? 0 : fileRow(row), column: col, values: [[text]] })
      .then(() => cell.classList.remove('waiting'));
  }

  /**
   * The keys while a cell is written: Enter and Tab keep the text and move, Escape drops it.
   * @param {KeyboardEvent} event the key
   */
  function editKey(event) {
    // the keys of the grid do not apply here; a key of an unfinished accent is for the keyboard
    event.stopPropagation();
    if (event.isComposing) return;
    const { row, col, field } = editing;
    if (event.key === 'Enter' && event.altKey) {
      // a new line inside the cell, as in Excel
      event.preventDefault();
      field.setRangeText('\n', field.selectionStart, field.selectionEnd, 'end');
      field.rows = field.value.split('\n').length;
    } else if (event.key === 'Escape' || event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault();
      finishEdit(event.key !== 'Escape');
      const step = event.shiftKey ? -1 : 1;
      if (row >= 0) {
        select({
          row: row + (event.key === 'Enter' ? step : 0), col: col + (event.key === 'Tab' ? step : 0),
        });
      }
      focus();
    } else if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
      // the text goes in the table first, then the window saves the file
      finishEdit(true);
      focus();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 's', metaKey: event.metaKey, ctrlKey: event.ctrlKey }));
    }
  }

  // ---------------------------------------------------------------- keyboard, pointer and clipboard

  /** Give the keyboard to the grid. */
  function focus() {
    // a selected character makes every browser send the copy event
    keys.value = ' ';
    keys.focus({ preventScroll: true });
    keys.select();
  }

  /**
   * The keys of the grid.
   * @param {KeyboardEvent} event the key
   */
  function gridKey(event) {
    if (!sheet || event.isComposing) return;
    const command = event.metaKey || event.ctrlKey;
    const key = event.key;
    const lower = key.toLowerCase();

    // the arrows move the selection, with Shift its end, with Cmd or Ctrl to the edge of the table
    const end = event.shiftKey ? { row: selection.toRow, col: selection.toCol } : { row: selection.row, col: selection.col };
    const far = command ? Infinity : 1;
    const moves = {
      ArrowUp: { row: end.row - far, col: end.col }, ArrowDown: { row: end.row + far, col: end.col },
      ArrowLeft: { row: end.row, col: end.col - far }, ArrowRight: { row: end.row, col: end.col + far },
      Home: { row: command ? 0 : end.row, col: 0 }, End: { row: command ? Infinity : end.row, col: Infinity },
      PageUp: { row: end.row - PAGE_ROWS, col: end.col }, PageDown: { row: end.row + PAGE_ROWS, col: end.col },
    };
    if (moves[key]) {
      const to = moves[key];
      select(event.shiftKey ? { row: selection.row, col: selection.col, toRow: to.row, toCol: to.col } : to);
    } else if (command && lower === 'a') {
      select({ row: 0, col: 0, toRow: Infinity, toCol: Infinity }, false);
    } else if (command && lower === 'z') {
      actions.step(path, event.shiftKey ? 'redo' : 'undo');
    } else if (command && lower === 'y') {
      actions.step(path, 'redo');
    } else if (key === 'Enter' || key === 'F2') {
      startEdit(selection.row, selection.col);
    } else if (key === 'Delete' || key === 'Backspace') {
      clearCells();
    } else if (key.length === 1 && !command) {
      // a character starts a new text in the cell, as in a spreadsheet; Option gives symbols such as @ and #
      startEdit(selection.row, selection.col, key);
    } else return;
    event.preventDefault();
  }

  keys.addEventListener('keydown', gridKey);
  keys.addEventListener('copy', (event) => copyCells(event));
  keys.addEventListener('cut', (event) => { copyCells(event); clearCells(); });
  keys.addEventListener('paste', (event) => {
    // one copied cell fills the whole selection; a block goes from its corner
    event.preventDefault();
    const text = event.clipboardData.getData('text/plain');
    if (!sheet || !text) return;
    const values = fromClipboard(text);
    const area = block();
    if (values.length === 1 && values[0].length === 1 && area.rows) {
      fill(Array.from({ length: area.rows }, () => Array(area.cols).fill(values[0][0])));
    } else fill(values);
  });

  /**
   * Put the selected cells in the clipboard.
   * @param {ClipboardEvent} event the copy or the cut
   */
  function copyCells(event) {
    event.preventDefault();
    if (!sheet) return;
    const area = block();
    const rows = sheet.rows.slice(area.top, area.bottom + 1);
    event.clipboardData.setData('text/plain', toClipboard(rows.map((row) => (
      Array.from({ length: area.cols }, (_, at) => row[area.left + at] ?? '')))));
  }

  /**
   * Find what is under the pointer.
   * @param {Event} event the event
   * @returns {Object|null} `row` (-1 on the names), `col` (-1 on the row numbers), or null outside the cells
   */
  function under(event) {
    const cell = event.target.closest('td, th');
    if (!cell || !grid?.contains(cell)) return null;
    return { row: cell.closest('thead') ? -1 : cell.parentElement.sectionRowIndex, col: cell.cellIndex - 1 };
  }

  /**
   * Select what was pressed: a cell, a row by its number, a column by its name or everything by the corner.
   * @param {Object} spot the place from `under`
   * @param {boolean} extend whether to extend the selection there, as with Shift
   */
  function pick(spot, extend) {
    if (spot.row < 0 && spot.col < 0) select({ row: 0, col: 0, toRow: Infinity, toCol: Infinity }, false);
    else if (spot.row < 0) selectLines('cols', extend ? selection.col : spot.col, spot.col);
    else if (spot.col < 0) selectLines('rows', extend ? selection.row : spot.row, spot.row);
    else if (extend) select({ row: selection.row, col: selection.col, toRow: spot.row, toCol: spot.col }, false);
    else select(spot, false);
  }

  scroll.addEventListener('mousedown', (event) => {
    // the field of a cell keeps the pointer; elsewhere the keyboard goes to the grid, which keeps what was written
    const spot = under(event);
    if (!spot || event.target.closest('.table-input')) return;
    event.preventDefault();
    if (document.activeElement !== keys) focus();
    if (event.button !== 0 || event.ctrlKey) return;
    closeFloatingMenu();
    pick(spot, event.shiftKey);
    dragging = spot.row < 0 ? 'cols' : spot.col < 0 ? 'rows' : 'cells';
  });
  scroll.addEventListener('mouseover', (event) => {
    // dragging extends the selection, in the direction it began
    const spot = dragging && event.buttons === 1 && under(event);
    if (!spot) return;
    if (dragging === 'cols') spot.row = -1;
    if (dragging === 'rows') spot.col = -1;
    if ((dragging === 'cells' && (spot.row < 0 || spot.col < 0)) || (spot.row < 0 && spot.col < 0)) return;
    pick(spot, true);
  });
  document.addEventListener('mouseup', () => { dragging = ''; });
  scroll.addEventListener('dblclick', (event) => {
    const spot = under(event);
    if (spot && spot.col >= 0 && !event.target.closest('.table-input')) startEdit(spot.row, spot.col);
  });
  scroll.addEventListener('contextmenu', (event) => {
    // the menu acts on the selection, so a press outside it selects first
    const spot = under(event);
    if (!spot || event.target.closest('.table-input')) return;
    event.preventDefault();
    const area = block();
    const inside = (spot.row < 0 ? selection.kind === 'cols' : spot.row >= area.top && spot.row <= area.bottom)
      && (spot.col < 0 ? selection.kind === 'rows' : spot.col >= area.left && spot.col <= area.right);
    if (!inside) pick(spot, false);
    openMenu([...insertItems(), null, ...deleteItems(), null, ...sortItems(), null, ...widthItems(), null, ...freezeItems()], { x: event.clientX, y: event.clientY });
  });

  // ---------------------------------------------------------------- the bar and the menus

  /** @returns {string} the name of the column of the selection, short enough for a menu */
  function columnName() {
    const name = sheet.columns[selection.col]?.name || `column ${selection.col + 1}`;
    return name.length > 24 ? `${name.slice(0, 23)}…` : name;
  }

  /**
   * Keep the entries that suit the selection: whole rows have no entry for columns, and whole columns none for rows.
   * @param {Array<Object>} items the entries, with `on` (`rows` or `cols`) when they are about one of the two
   * @returns {Array<Object>} the entries to show
   */
  function suited(items) {
    return items.filter((item) => !item.on || selection.kind === 'cells' || item.on === selection.kind);
  }

  /** @returns {Array<Object>} the entries that add rows and columns */
  function insertItems() {
    const area = block();
    const rows = area.rows > 1 ? `${area.rows} rows` : 'row';
    const cols = area.cols > 1 ? `${area.cols} columns` : 'column';
    return suited([
      { label: `Insert ${rows} above`, run: () => insertRows(false), edits: true, on: 'rows' },
      { label: `Insert ${rows} below`, run: () => insertRows(true), edits: true, on: 'rows' },
      { label: `Insert ${cols} left`, run: () => insertCols(false), edits: true, on: 'cols' },
      { label: `Insert ${cols} right`, run: () => insertCols(true), edits: true, on: 'cols' },
    ]);
  }

  /** @returns {Array<Object>} the entries that take something away */
  function deleteItems() {
    const area = block();
    return suited([
      { label: area.rows > 1 ? `Delete ${area.rows} rows` : 'Delete row', run: deleteRows, edits: true, off: !area.rows, on: 'rows' },
      { label: area.cols > 1 ? `Delete ${area.cols} columns` : 'Delete column', run: deleteCols, edits: true, off: area.cols >= width(), on: 'cols' },
      { label: 'Clear the cells', run: clearCells, edits: true, off: !area.rows },
    ]);
  }

  /** @returns {Array<Object>} the entries about the column of the selection */
  function sortItems() {
    const numbers = NUMBER_TYPES.has(sheet.columns[selection.col]?.type);
    return [
      { label: `Sort by “${columnName()}”, ${numbers ? 'smallest' : 'A'} first`, run: () => sort(false), edits: true, off: !sheet.columns[selection.col] },
      { label: `Sort by “${columnName()}”, ${numbers ? 'largest' : 'Z'} first`, run: () => sort(true), edits: true, off: !sheet.columns[selection.col] },
      { label: `Rename “${columnName()}”`, run: () => startEdit(-1, selection.col), edits: true, off: !sheet.header || !sheet.columns[selection.col] },
    ];
  }

  /** @returns {Array<Object>} the entries that keep rows and columns in sight, which work on a read-only table too */
  function freezeItems() {
    const frozen = freezeOf();
    const area = block();
    return [
      { label: 'Freeze first column', run: () => freeze({ ...frozen, cols: 1 }), active: frozen.cols === 1 },
      { label: `Freeze columns up to “${sheet.columns[area.right]?.name || `column ${area.right + 1}`}”`, run: () => freeze({ ...frozen, cols: area.right + 1 }), off: frozen.cols === area.right + 1 },
      { label: 'Freeze first row', run: () => freeze({ ...frozen, rows: 1 }), active: frozen.rows === 1, off: !area.rows },
      { label: `Freeze rows up to ${area.bottom + 1}`, run: () => freeze({ ...frozen, rows: area.bottom + 1 }), off: !area.rows || frozen.rows === area.bottom + 1 },
      { label: 'Unfreeze', run: () => freeze({ rows: 0, cols: 0 }), off: !frozen.rows && !frozen.cols },
    ];
  }

  /**
   * Open a menu of the table.
   * @param {Array<Object|null>} items the entries: `label`, `run`, `edits` (off when read-only), `off` and `active`;
   *   null for a line
   * @param {Object} spot where, as `showFloatingMenu`
   */
  function openMenu(items, spot) {
    // the keyboard goes back to the grid before the entry runs, which may give it to a cell
    showFloatingMenu(items.map((item) => (item ? h('button', {
      class: `ctx-item${item.active ? ' active' : ''}`, role: 'menuitem', type: 'button', text: item.label,
      disabled: item.off || (item.edits && view.read_only) ? 'disabled' : null,
      on: { click: () => { closeFloatingMenu(); focus(); item.run(); } },
    }) : h('div', { class: 'ctx-sep', role: 'separator' }))), spot, { onEscape: focus });
  }

  /**
   * Draw the bar above the table: the sheets, the tools, where the selection is and how much is shown.
   */
  function drawBar() {
    // a tool that opens a menu under itself
    const menu = (label, title, items, edits) => h('button', {
      type: 'button', class: 'btn-view', title, 'aria-haspopup': 'menu', disabled: edits && view.read_only ? 'disabled' : null,
      'aria-pressed': label === 'Freeze' ? String(Boolean(freezeOf().rows || freezeOf().cols)) : null,
      on: { click: (event) => { event.stopPropagation(); openMenu(items(), { below: event.currentTarget.getBoundingClientRect() }); } },
    }, [label, icon('chevron', 10, 'table-more')]);
    const step = (name, title) => h('button', {
      type: 'button', class: 'icon-btn', 'aria-label': title, title, disabled: actions.canStep(path, name) ? null : 'disabled',
      on: { click: () => { focus(); actions.step(path, name); } },
    }, [icon(name, 16)]);

    // the sheets of a workbook
    const names = view.sheets.length > 1 ? [h('div', { class: 'table-sheets' }, view.sheets.map((item) => h('button', {
      type: 'button', class: 'table-sheet', 'aria-pressed': String(item.name === sheet.name), text: item.name,
      on: { click: () => { sheets.set(path, item.name); draw(); focus(); } },
    })))] : [];

    // the tools, then what is selected and what is shown
    const count = plural(sheet.row_count, 'row');
    bar.replaceChildren(...names, h('div', { class: 'table-tools', role: 'toolbar', 'aria-label': 'Table tools' }, [
      step('undo', 'Undo the last change of the table'),
      step('redo', 'Redo'),
      menu('Insert', 'Add rows or columns next to the selection', insertItems, true),
      menu('Delete', 'Delete the selected rows or columns', deleteItems, true),
      menu('Column', 'Sort by the selected column, rename it or reset its width', () => [...sortItems(), null, ...widthItems()], false),
      menu('Freeze', 'Keep the first rows or columns in sight while you scroll. It does not change the file.', freezeItems, false),
    ]), position, h('span', { class: 'table-count', text: `${sheet.shown < sheet.row_count ? `The first ${sheet.shown} of ${count}` : count}, ${plural(sheet.columns.length, 'column')}` }));
  }

  // ---------------------------------------------------------------- drawing

  /**
   * Draw the chosen sheet, keeping the scroll, the selection and the cell being written.
   */
  function draw() {
    // what is being written goes on in the new cells; without `editing` the old field cannot save itself on leaving
    const writing = editing;
    const caret = writing && [writing.field.selectionStart, writing.field.selectionEnd];
    const hadKeys = el.contains(document.activeElement);
    const same = sheet && grid && grid.dataset.place;
    const scrolled = [scroll.scrollTop, scroll.scrollLeft];
    editing = null;

    // the sheet chosen for this file, or the first; a row longer than the header keeps its extra cells
    sheet = view.sheets.find((item) => item.name === sheets.get(path)) || view.sheets[0];
    sheet.width = sheet.rows.reduce((most, row) => Math.max(most, row.length), sheet.columns.length);
    const columns = Array.from({ length: sheet.width }, (_, at) => sheet.columns[at] || { name: '', type: '' });

    // the header names each column and its type
    const head = h('tr', {}, [
      h('th', { class: 'row-number', text: '#' }),
      ...columns.map((column) => h('th', { title: column.type ? `${column.name}\nType: ${column.type}` : null }, [
        h('span', { text: column.name }), h('span', { class: 'column-type', text: column.type }),
        // the right edge: drag it to resize, double click it to fit the content
        h('span', { class: 'column-resize', title: 'Drag to resize, double click to fit', on: {
          mousedown: dragWidth,
          dblclick: (event) => { event.stopPropagation(); saveWidth(event.target.closest('th').cellIndex - 1); },
        } }),
      ])),
    ]);

    // one line per row, numbered, with the numbers aligned to the right
    const body = sheet.rows.map((row, number) => h('tr', {}, [
      h('td', { class: 'row-number', text: String(number + 1) }),
      ...columns.map((column, at) => h('td', { class: NUMBER_TYPES.has(column.type) ? 'number' : null, text: row[at] ?? '' })),
    ]));
    grid = h('table', { class: 'table-grid' }, [h('thead', {}, [head]), h('tbody', {}, body)]);
    grid.dataset.place = place();
    painted = [];
    watcher.disconnect();
    scroll.replaceChildren(grid);
    if (!bar.isConnected) el.replaceChildren(bar, scroll, keys);
    drawBar();
    const widths = actions.widths(place());
    columns.forEach((column, at) => { if (widths[widthKey(at)]) sizeColumn(at, widths[widthKey(at)]); });
    placeFrozen();
    watcher.observe(grid);

    // the same table stays where it was; another one goes back to its own selection
    const stays = same === place();
    [scroll.scrollTop, scroll.scrollLeft] = stays ? scrolled : [0, 0];
    select(selections.get(place()) || { row: 0, col: 0 }, false);
    if (writing && stays && cellAt(writing.row, writing.col)) {
      startEdit(writing.row, writing.col, writing.field.value);
      if (editing) editing.field.setSelectionRange(...caret);
    } else if (hadKeys) focus();
  }

  return {
    /**
     * Show a table.
     * @param {string} file the file
     * @param {Object} next the answer of `table_view`
     */
    show(file, next) {
      // the same answer is already on screen, with what is being written in it
      if (file === path && next === view) {
        drawBar();
        return;
      }
      path = file;
      view = next;
      if (view.sheets.length) draw();
      else this.note('This file has no sheets.');
    },
    /**
     * Show a line of text in place of the table.
     * @param {string} text the text
     * @param {HTMLElement} [button] a button after it
     */
    note(text, button) {
      // forget the table, so it is drawn again after this
      view = null;
      sheet = null;
      grid = null;
      editing = null;
      watcher.disconnect();
      el.replaceChildren(h('div', { class: 'table-note' }, [h('p', { text }), ...(button ? [button] : [])]));
    },
    /** @returns {string} the file on screen, or an empty string */
    shown() { return view ? path : ''; },
    /** Keep what is being written in a cell, before the file is saved or hidden. */
    commit() { if (editing) finishEdit(true); },
    focus,
  };
}
