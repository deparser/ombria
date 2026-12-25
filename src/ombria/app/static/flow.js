/**
 * The flow window: the map of the live chat, as it happens. flowmap.js draws it; this file only asks the app for new
 * steps. The words of the messages are not here: they are in the Detail tab of the chat.
 */
import { createMap } from './flowmap.js';

// how often the window asks for new steps
const POLL_MILLISECONDS = 300;

const map = createMap(document.getElementById('flow'));

/**
 * Ask for new steps and draw them, then ask again in a moment.
 */
async function poll() {
  try {
    const [since, generation] = map.since();
    map.update(await window.pywebview.api.flow(since, generation));
  } finally {
    setTimeout(poll, POLL_MILLISECONDS);
  }
}

if (window.pywebview && window.pywebview.api) poll();
else window.addEventListener('pywebviewready', poll, { once: true });
