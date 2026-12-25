/**
 * The viewer: a picture or the pages of a PDF, drawn by Python (`preview`), and a note for a file with no preview.
 *
 * It only shows. A file that cannot be edited here can be opened with its own app. Nothing here reaches the model.
 */
import { h } from './widgets.js';

// the zoom goes by these steps; 1 fits the pane
const ZOOM_STEPS = [0.5, 0.75, 1, 1.5, 2, 3, 4];
const FIT = ZOOM_STEPS.indexOf(1);
// a page is not stretched over a wide pane, and an unread page has the shape of an A4 sheet
const PAGE_WIDTH = 900;
const PAGE_RATIO = 1.414;
// the space around a picture that fits the pane
const MARGIN = 32;

/**
 * Create the viewer of a group.
 * @param {HTMLElement} parent the element to fill
 * @param {Object} host `load(path, page)` asks Python for a picture, `open(path, reveal)` opens the file elsewhere
 * @returns {{show: function(Object): void, close: function(): void}} the viewer
 */
export function createViewer(parent, host) {
  // what is on screen: the version tells whether the file changed since it was drawn
  let shown = '';
  let zoom = FIT;
  let sheets = [];
  let observer = null;

  const pane = h('div', { class: 'viewer-scroll', tabindex: '0', role: 'group', 'aria-label': 'Preview' });
  const count = h('span', { class: 'viewer-count', role: 'status' });
  const button = (label, title, run) => h('button', { class: 'table-sheet', type: 'button', text: label, title, 'aria-label': title, on: { click: run } });
  const smaller = button('−', 'Zoom out', () => setZoom(zoom - 1));
  const fit = button('Fit', 'Fit to the pane', () => setZoom(FIT));
  const larger = button('+', 'Zoom in', () => setZoom(zoom + 1));
  let path = '';
  const zooms = h('span', { class: 'viewer-zoom' }, [smaller, fit, larger]);
  parent.append(h('div', { class: 'table-bar' }, [
    zooms, count,
    h('span', { class: 'viewer-open' }, [
      button('Open with default app', 'Open with default app', () => host.open(path, false)),
      button('Show in Finder', 'Show in Finder', () => host.open(path, true)),
    ]),
  ]), pane);

  /**
   * Give every picture its width: fitted to the pane, times the zoom.
   */
  function layout() {
    // a picture is never larger than its pixels when it fits; a page fits the width only, as its text is read
    const width = Math.max(80, pane.clientWidth - MARGIN);
    const height = Math.max(80, pane.clientHeight - MARGIN);
    for (const sheet of sheets) {
      const base = sheet.page ? Math.min(width, PAGE_WIDTH) : Math.min(width, sheet.width || width, height / sheet.ratio);
      sheet.el.style.width = `${Math.round(base * ZOOM_STEPS[zoom])}px`;
      sheet.el.style.aspectRatio = `1 / ${sheet.ratio}`;
    }
    smaller.disabled = zoom === 0;
    larger.disabled = zoom === ZOOM_STEPS.length - 1;
  }

  /**
   * Change the zoom, keeping the same part of the file in view.
   * @param {number} step the place in `ZOOM_STEPS`
   */
  function setZoom(step) {
    const place = pane.scrollTop / Math.max(1, pane.scrollHeight);
    zoom = Math.min(ZOOM_STEPS.length - 1, Math.max(0, step));
    layout();
    pane.scrollTop = place * pane.scrollHeight;
  }

  /**
   * Say something in place of the preview.
   * @param {string} text the message
   */
  function note(text) {
    if (observer) observer.disconnect();
    sheets = [];
    zooms.hidden = true;
    count.textContent = '';
    pane.replaceChildren(h('div', { class: 'viewer-note', text }));
  }

  /**
   * Put a drawn picture in its sheet.
   * @param {Object} sheet the sheet
   * @param {Object} result the answer of `load`
   */
  function fill(sheet, result) {
    sheet.width = result.width;
    sheet.ratio = result.height / result.width;
    const name = path.split('/').pop();
    sheet.el.replaceChildren(h('img', { src: result.image, alt: sheet.page ? `${name}, page ${sheet.page}` : name, draggable: 'false' }));
  }

  /**
   * Draw a page when it comes near the pane, so a long PDF opens at once.
   * @param {Array<IntersectionObserverEntry>} entries what moved
   */
  async function arrive(entries) {
    const key = shown;
    for (const entry of entries) {
      const sheet = sheets.find((item) => item.el === entry.target);
      if (!entry.isIntersecting || !sheet || sheet.asked) continue;
      sheet.asked = true;
      const result = await host.load(path, sheet.page - 1);
      if (key !== shown) return;
      if (result.error) sheet.el.replaceChildren(h('div', { class: 'viewer-note', text: result.error }));
      else fill(sheet, result);
      layout();
    }
  }

  /**
   * Show a file. The same version of the same file stays as it is, with its zoom and its place.
   * @param {Object} tab the file: `path`, `version`, `viewer` and `message`
   */
  async function show(tab) {
    const key = `${tab.path}\n${tab.version}`;
    if (key === shown) { layout(); return; }
    if (tab.path !== path) zoom = FIT;
    shown = key;
    path = tab.path;
    if (tab.viewer === 'other') { note(`${tab.message} You can open it with its own app.`); return; }

    // the first picture tells how many pages there are; an answer that arrives too late is dropped
    note('Drawing the preview…');
    const first = await host.load(path, 0);
    if (key !== shown) return;
    if (first.error) { note(`${first.error}. You can open it with its own app.`); return; }

    // one sheet for each page, empty until it is near the pane
    const isPdf = tab.viewer === 'pdf';
    sheets = Array.from({ length: first.pages }, (_, index) => ({
      el: h('div', { class: `viewer-sheet${isPdf ? ' page' : ''}` }), page: isPdf ? index + 1 : 0, ratio: PAGE_RATIO, width: 0, asked: index === 0,
    }));
    fill(sheets[0], first);
    zooms.hidden = false;
    count.textContent = isPdf ? `${first.pages} page${first.pages === 1 ? '' : 's'}` : '';
    pane.replaceChildren(...sheets.map((sheet) => sheet.el));
    pane.scrollTop = 0;
    layout();
    observer = new IntersectionObserver(arrive, { root: pane, rootMargin: '600px' });
    for (const sheet of sheets.slice(1)) observer.observe(sheet.el);
  }

  /**
   * Forget the file, so its pictures leave the memory.
   */
  function close() {
    if (!shown) return;
    shown = '';
    path = '';
    note('');
  }

  // a pane that changes size fits its pictures again
  new ResizeObserver(() => { if (sheets.length) layout(); }).observe(pane);
  /**
   * Zoom by one step, for the keys of the window.
   * @param {number} change 1 for larger, -1 for smaller, 0 to fit the pane
   */
  function zoomBy(change) { if (sheets.length) setZoom(change ? zoom + change : FIT); }

  return { show, close, zoomBy };
}
