// Start screen: choose a folder, or one of the recent ones. The folder opens in this same window.
(function () {
  'use strict';

  const message = document.getElementById('message');

  /**
   * Call a method of the Python API, turning a failure of the bridge into the shape of an API error.
   * @param {string} method the name of the method
   * @param {...*} args its arguments
   * @returns {Promise<*>} the result
   */
  async function call(method, ...args) {
    try {
      return await window.pywebview.api[method](...args);
    } catch (error) {
      return { error: String(error) };
    }
  }

  /**
   * Open a folder in this window.
   * @param {string} path the folder
   */
  async function open(path) {
    // the API loads the page of the folder itself once it is ready
    const result = await call('switch_folder', path);
    if (result && result.error) message.textContent = result.error;
  }

  /**
   * Ask for a folder with the system dialog, then open it.
   */
  async function choose() {
    const picked = await call('pick_folder');
    if (picked.error) message.textContent = picked.error;
    else if (picked.path) open(picked.path);
  }

  /**
   * Draw the recent folders.
   */
  async function start() {
    document.getElementById('open').addEventListener('click', choose);
    const found = await call('recent_folders');
    if (found.error || !found.folders.length) return;

    // one button per folder: its name, and below it the full path
    const list = document.getElementById('recent');
    for (const path of found.folders) {
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      const name = document.createElement('span');
      name.textContent = path.split('/').filter(Boolean).pop() || path;
      const full = document.createElement('span');
      full.className = 'folder-path';
      full.textContent = path;
      button.append(name, full);
      button.addEventListener('click', () => open(path));
      item.append(button);
      list.append(item);
    }
    document.getElementById('recent-box').hidden = false;
  }

  if (window.pywebview && window.pywebview.api) start();
  else window.addEventListener('pywebviewready', start);
})();
