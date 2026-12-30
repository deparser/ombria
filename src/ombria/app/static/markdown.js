/**
 * A small Markdown renderer for the assistant's answers.
 *
 * It builds DOM nodes and never sets HTML, so nothing in an answer can run as markup. Supported: headings, paragraphs,
 * bold, italic, inline code, fenced code, bullet and numbered lists, block quotes, tables and horizontal rules.
 * Links are shown as text with their address, never as clickable links.
 *
 * The private values Ombria put back in an answer are marked, wherever they fall. Two characters no text uses carry
 * their edges through the parsing.
 */

const OPEN = '\uE000';
const CLOSE = '\uE001';
const RESTORED_TIP = 'Protected value\nThe model wrote a placeholder here. Ombria put the real value back, on this computer.';

/**
 * Make an element.
 * @param {string} tag the tag name
 * @param {Object} props `class`, `text` and `title`
 * @param {Array} children child nodes or strings
 * @returns {HTMLElement} the element
 */
function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  if (props.class) node.className = props.class;
  if (props.text !== undefined) node.textContent = props.text;
  if (props.title) node.title = props.title;
  for (const child of children) node.append(child);
  return node;
}

/**
 * Put the edges of the restored values in a text.
 * @param {string} source the text of an answer
 * @param {Array<Array<number>>} restored the start and end of each value, in characters as Python counts them
 * @returns {string} the text with the edges
 */
function withEdges(source, restored) {
  // the two characters are dropped from the text itself, so an answer cannot draw a mark of its own
  const letters = Array.from(source, (letter) => (letter === OPEN || letter === CLOSE ? '' : letter));

  // blocks are read line by line, so a value on two lines gets edges on each
  for (const [start, end] of restored) {
    const value = letters.slice(start, end).join('').replace(/\n/g, `${CLOSE}\n${OPEN}`);
    letters.fill('', start, end);
    letters[start] = OPEN + value + CLOSE;
  }
  return letters.join('');
}

/**
 * Turn the edges in a piece of text into marks.
 * @param {string} text a text without other markup
 * @returns {Array} nodes and strings
 */
function marked(text) {
  // a value cut by the markup around it can leave a single edge, which is only dropped
  return text.split(/(\uE000[^\uE000\uE001]+\uE001)/).map((piece) => {
    const plain = piece.replace(/[\uE000\uE001]/g, '');
    const whole = piece.length > 2 && piece.startsWith(OPEN) && piece.endsWith(CLOSE);
    return whole ? el('mark', { class: 'restored lv3', text: plain, title: RESTORED_TIP }) : plain;
  }).filter((piece) => piece !== '');
}

/**
 * Render the inline parts of a line: code, bold, italic and links.
 * @param {string} text one line of text
 * @returns {Array} nodes and strings
 */
function inline(text) {
  // the earliest match wins; code is taken first so its content stays untouched
  const pattern = /`([^`]+)`|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|\[([^\]]+)\]\(([^)\s]+)\)/;
  const nodes = [];
  let rest = text;
  for (;;) {
    const match = pattern.exec(rest);
    if (!match) break;
    if (match.index) nodes.push(...marked(rest.slice(0, match.index)));
    if (match[1] !== undefined) nodes.push(el('code', {}, marked(match[1])));
    else if (match[2] !== undefined || match[3] !== undefined) nodes.push(el('strong', {}, inline(match[2] ?? match[3])));
    else if (match[4] !== undefined) nodes.push(el('em', {}, inline(match[4])));
    else nodes.push(el('span', { class: 'md-link' }, marked(`${match[5]} (${match[6]})`)));
    rest = rest.slice(match.index + match[0].length);
  }
  nodes.push(...marked(rest));
  return nodes;
}

/**
 * Split a table row into cells.
 * @param {string} line a line such as `| a | b |`
 * @returns {string[]} the trimmed cells
 */
function cells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((cell) => cell.trim());
}

/**
 * Turn a Markdown text into nodes.
 * @param {string} source the text of an answer
 * @param {Array<Array<number>>} [restored] where the values Ombria put back are, to mark them
 * @returns {HTMLElement} a div with the rendered blocks
 */
export function renderMarkdown(source, restored = []) {
  const root = el('div', { class: 'md' });
  const lines = withEdges(source, restored).replace(/\r\n/g, '\n').split('\n');
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];

    // fenced code runs to the closing fence, or to the end of the text
    if (/^```/.test(line)) {
      const body = [];
      index += 1;
      while (index < lines.length && !/^```/.test(lines[index])) body.push(lines[index++]);
      index += 1;
      root.append(el('pre', { class: 'md-code' }, [el('code', {}, marked(body.join('\n')))]));
      continue;
    }
    if (!line.trim()) { index += 1; continue; }

    // headings and rules
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      root.append(el(`h${Math.min(heading[1].length + 2, 6)}`, { class: 'md-h' }, inline(heading[2])));
      index += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,})\s*$/.test(line)) { root.append(el('hr')); index += 1; continue; }

    // a table: a header row, a separator row, then the body rows
    if (line.includes('|') && /^\s*\|?\s*:?-{2,}/.test(lines[index + 1] || '')) {
      const head = cells(line);
      index += 2;
      const rows = [];
      while (index < lines.length && lines[index].includes('|') && lines[index].trim()) rows.push(cells(lines[index++]));
      root.append(el('div', { class: 'md-table-wrap' }, [el('table', { class: 'md-table' }, [
        el('thead', {}, [el('tr', {}, head.map((cell) => el('th', {}, inline(cell))))]),
        el('tbody', {}, rows.map((row) => el('tr', {}, row.map((cell) => el('td', {}, inline(cell)))))),
      ])]));
      continue;
    }

    // lists: consecutive items of the same kind
    const item = /^\s*(?:([-*+])|(\d+)[.)])\s+(.*)$/.exec(line);
    if (item) {
      const ordered = item[2] !== undefined;
      const list = el(ordered ? 'ol' : 'ul', { class: 'md-list' });
      while (index < lines.length) {
        const next = /^\s*(?:([-*+])|(\d+)[.)])\s+(.*)$/.exec(lines[index]);
        if (!next || (next[2] !== undefined) !== ordered) break;
        list.append(el('li', {}, inline(next[3])));
        index += 1;
      }
      root.append(list);
      continue;
    }

    // a quote
    if (/^>\s?/.test(line)) {
      const quote = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) quote.push(lines[index++].replace(/^>\s?/, ''));
      root.append(el('blockquote', { class: 'md-quote' }, inline(quote.join(' '))));
      continue;
    }

    // a paragraph runs until a blank line or the start of another block
    const paragraph = [];
    while (index < lines.length && lines[index].trim() && !/^(```|#{1,6}\s|>\s?|\s*[-*+]\s|\s*\d+[.)]\s)/.test(lines[index])) {
      paragraph.push(lines[index++]);
    }
    if (!paragraph.length) { paragraph.push(lines[index++]); }
    root.append(el('p', { class: 'md-p' }, inline(paragraph.join(' '))));
  }
  return root;
}
