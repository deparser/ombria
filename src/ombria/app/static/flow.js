/**
 * The flow window: the steps of the live chat in two lanes, as they happen. flowview.js draws them; this file only
 * asks the app for new steps.
 */
import { createLanes } from './flowview.js';

// how often the window asks for new steps
const POLL_MILLISECONDS = 700;

// the window itself scrolls, so the lanes follow the newest step through it
const lanes = createLanes(document.getElementById('flow'), {
  empty: 'Send a message in the main window: every step appears here as it happens.',
  scroller: () => document.scrollingElement,
});

/**
 * Ask for new steps and draw them, then ask again in a moment.
 */
async function poll() {
  try {
    const [since, generation] = lanes.since();
    lanes.update(await window.pywebview.api.flow(since, generation));
  } finally {
    setTimeout(poll, POLL_MILLISECONDS);
  }
}

if (window.pywebview && window.pywebview.api) poll();
else window.addEventListener('pywebviewready', poll, { once: true });
