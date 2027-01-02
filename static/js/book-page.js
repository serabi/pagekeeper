/* ═══════════════════════════════════════════
   PageKeeper: shared behaviour for book pages
   ═══════════════════════════════════════════
   <button data-open="dialog-id"> opens a <dialog>.
   <button data-close> closes the one it sits in. */

(function () {
  'use strict';

  function place(dialog) {
    const trigger = document.getElementById(dialog.dataset.anchor);
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    dialog.style.setProperty('--top', `${rect.bottom + 4}px`);
    dialog.style.setProperty('--left', `${Math.max(16, rect.right - dialog.offsetWidth)}px`);
  }

  window.openDialog = function (id) {
    const dialog = document.getElementById(id);
    if (!dialog) return;
    document.querySelectorAll('dialog.bp-dialog[open]').forEach(open => open.close());
    dialog.showModal();
    const trigger = document.getElementById(dialog.dataset.anchor);
    if (trigger) {
      trigger.scrollIntoView({ block: 'nearest' });
      place(dialog);
      trigger.setAttribute('aria-expanded', 'true');
    }
  };

  /* JSON request that throws an Error with the server's own message. */
  window.bookApi = async function (path, method = 'POST', body = {}) {
    const response = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: method === 'GET' || method === 'DELETE' ? undefined : JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || data.success === false || data.error) {
      throw new Error(data?.error || 'Something went wrong. Try again.');
    }
    return data;
  };

  window.setFeedback = function (message, state) {
    const status = document.getElementById('bp-feedback');
    status.textContent = message || '';
    status.dataset.state = state || '';
  };

  document.querySelectorAll('dialog.bp-dialog').forEach(dialog => {
    dialog.addEventListener('close', () => {
      document.getElementById(dialog.dataset.anchor)?.setAttribute('aria-expanded', 'false');
    });
    // A press that starts on the backdrop closes; one that starts inside (selecting text) does not.
    dialog.addEventListener('pointerdown', event => {
      if (event.target !== dialog) return;
      const box = dialog.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
        event.preventDefault();
        dialog.close();
      }
    });
  });

  document.addEventListener('click', event => {
    const open = event.target.closest('[data-open]');
    if (open) {
      openDialog(open.dataset.open);
      return;
    }
    if (event.target.closest('[data-close]')) event.target.closest('dialog').close();
  });

  window.addEventListener('resize', () => {
    const dialog = document.querySelector('dialog[data-anchor][open]');
    if (dialog) place(dialog);
  });

  // ── "Read more" appears only when the text is meaningfully longer than its clamp ──
  window.setupClamps = function () {
    document.querySelectorAll('[data-clamp]').forEach(block => {
      if (block.dataset.clampReady || !block.offsetParent) return;
      block.dataset.clampReady = 'true';
      const lines = Number(block.dataset.clamp);
      const lineHeight = parseFloat(getComputedStyle(block).lineHeight);
      if (block.scrollHeight <= lineHeight * (lines + 2.5)) return;
      block.classList.add('bp-clamp');
      if (!block.classList.contains('bp-desc')) block.style.setProperty('--lines', lines);
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'bp-link';
      button.textContent = 'Read more';
      button.setAttribute('aria-expanded', 'false');
      button.addEventListener('click', () => {
        const clamped = block.classList.toggle('bp-clamp');
        button.textContent = clamped ? 'Read more' : 'Show less';
        button.setAttribute('aria-expanded', String(!clamped));
      });
      block.after(button);
    });
  };
  setupClamps();
})();
