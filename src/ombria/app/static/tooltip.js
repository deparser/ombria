// Tooltips for the whole window. Any element with a `title` or a `data-tip` shows a small floating card after a short
// pause, on hover and on keyboard focus. The native `title` bubble is slow, unstyled and missing in some webviews, so
// the `title` is moved to `data-tip` the first time the pointer reaches the element.
//
// A tip is plain text. The first line is the heading; a line with a tab turns into a label and a value in two
// columns; any other line is a dim sentence.

const SHOW_DELAY = 400;
const QUICK_DELAY = 80;
const QUICK_WINDOW = 400;
const GAP = 8;
const MARGIN = 8;

let card = null;
let timer = 0;
let current = null;
let hiddenAt = 0;
// the element that was clicked: its tip stays away until the pointer leaves it
let clicked = null;

/**
 * The card, created the first time it is needed.
 * @returns {HTMLElement} the card
 */
function cardElement() {
  if (card) return card;
  card = document.createElement('div');
  card.id = 'tooltip';
  card.setAttribute('role', 'tooltip');
  document.body.append(card);
  return card;
}

/**
 * Read the text of an element, moving a `title` to `data-tip` so that the native bubble does not also show.
 * @param {HTMLElement} el the element
 * @returns {string} the text, empty when the element has none
 */
function tipOf(el) {
  if (el.hasAttribute('title')) {
    el.dataset.tip = el.getAttribute('title');
    el.removeAttribute('title');
  }
  return el.dataset.tip || '';
}

/**
 * Fill the card from a text: a heading, rows of label and value, and dim sentences.
 * @param {string} text the tip
 */
function fill(text) {
  const box = cardElement();
  box.replaceChildren();
  text.split('\n').forEach((line, index) => {
    if (!line.trim()) return;
    const row = document.createElement('div');
    if (line.includes('\t')) {
      const [label, value] = line.split('\t');
      row.className = 'tip-row';
      for (const part of [label, value]) {
        const span = document.createElement('span');
        span.textContent = part;
        row.append(span);
      }
    } else {
      row.className = index === 0 ? 'tip-head' : 'tip-line';
      row.textContent = line;
    }
    box.append(row);
  });
}

/**
 * Put the card under the element, or above it when there is no room, kept inside the window.
 * @param {HTMLElement} el the element
 */
function place(el) {
  const box = cardElement();
  const rect = el.getBoundingClientRect();
  const { width, height } = box.getBoundingClientRect();
  let top = rect.bottom + GAP;
  if (top + height > window.innerHeight - MARGIN) top = Math.max(MARGIN, rect.top - GAP - height);
  const left = Math.min(Math.max(MARGIN, rect.left + rect.width / 2 - width / 2), window.innerWidth - width - MARGIN);
  box.style.top = `${top}px`;
  box.style.left = `${left}px`;
}

/**
 * Hide the card and forget the element.
 */
function hide() {
  clearTimeout(timer);
  if (current) current.removeAttribute('aria-describedby');
  if (card && card.classList.contains('show')) hiddenAt = Date.now();
  if (card) card.classList.remove('show');
  current = null;
}

/**
 * Show the card for an element after the pause, or at once when another card was just closed.
 * @param {HTMLElement} el the element
 */
function schedule(el) {
  if (el === current || el === clicked) return;
  hide();
  const text = tipOf(el);
  if (!text) return;
  current = el;
  const delay = Date.now() - hiddenAt < QUICK_WINDOW ? QUICK_DELAY : SHOW_DELAY;
  timer = setTimeout(() => {
    // the element may have left the page, or its text may have changed, while waiting
    if (!el.isConnected) return;
    fill(tipOf(el) || text);
    cardElement().classList.add('show');
    place(el);
    el.setAttribute('aria-describedby', 'tooltip');
  }, delay);
}

document.addEventListener('mouseover', (event) => {
  const el = event.target instanceof Element ? event.target.closest('[data-tip], [title]') : null;
  if (el) schedule(el);
  else hide();
});
document.addEventListener('mouseout', (event) => {
  if (clicked && !clicked.contains(event.relatedTarget)) clicked = null;
  if (current && !current.contains(event.relatedTarget)) hide();
});
document.addEventListener('focusin', (event) => {
  const el = event.target instanceof Element ? event.target.closest('[data-tip], [title]') : null;
  if (el && el.matches(':focus-visible')) schedule(el);
});
document.addEventListener('focusout', hide);
document.addEventListener('mousedown', (event) => {
  clicked = event.target instanceof Element ? event.target.closest('[data-tip], [title]') : null;
  hide();
}, true);
document.addEventListener('keydown', hide, true);
document.addEventListener('scroll', hide, true);
window.addEventListener('blur', hide);
