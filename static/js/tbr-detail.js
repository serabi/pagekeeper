/* PageKeeper: individual Want to Read page */

(function () {
  'use strict';

  const ITEM = window.TBR_ITEM;
  const base = `/api/reading/tbr/${ITEM.id}`;
  const byId = id => document.getElementById(id);
  const patch = fields => bookApi(base, 'PATCH', fields);

  function say(status, message, state) {
    status.textContent = message || '';
    status.dataset.state = state || '';
  }

  /* Runs a request with its button off and any error shown in `status`. */
  async function attempt(button, status, work) {
    button.disabled = true;
    say(status, 'Saving…');
    try {
      await work();
      say(status);
    } catch (err) {
      say(status, err.message, 'error');
    } finally {
      button.disabled = false;
    }
  }

  const feedback = byId('bp-feedback');

  // ── Up Next ──
  const upNext = byId('toggle-up-next');
  upNext.addEventListener('click', () => {
    byId('book-menu').close();
    attempt(upNext, feedback, async () => {
      const priority = upNext.dataset.priority === '0' ? 1 : 0;
      await patch({ priority });
      upNext.dataset.priority = priority;
      upNext.textContent = priority ? 'Remove from Up Next' : 'Add to Up Next';
      byId('up-next').hidden = !priority;
    });
  });

  // ── Notes ──
  byId('note-form').addEventListener('submit', event => {
    event.preventDefault();
    const status = byId('note-status');
    attempt(event.target.querySelector('button'), status, () => patch({ notes: byId('tbr-notes').value }))
      .then(() => { if (!status.textContent) say(status, 'Saved.'); });
  });

  // ── Details ──
  byId('edit-form').addEventListener('submit', event => {
    event.preventDefault();
    const fields = Object.fromEntries([...new FormData(event.target)].map(([name, value]) => [name, value.trim()]));
    fields.page_count = Number(fields.page_count) || null;
    fields.release_year = Number(fields.release_year) || null;
    attempt(event.submitter, event.target.querySelector('.bp-feedback'), async () => {
      await patch(fields);
      location.reload();
    });
  });

  byId('change-cover').addEventListener('click', () => openCoverPicker(ITEM.title, async choice => {
    const url = choice && (choice.url || choice.cached_image);
    await patch({ cover_url: url });
    return url;
  }));

  // ── Search and pick, used for the library and for Hardcover ──
  function setupPicker(dialog, search, choose) {
    const form = dialog?.querySelector('.bp-search');
    if (!form) return;
    const results = dialog.querySelector('[data-results]');
    const status = dialog.querySelector('.bp-feedback');
    let request = 0;
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const current = ++request;
      results.replaceChildren();
      say(status, 'Searching…');
      try {
        const books = await search(form.querySelector('input').value.trim());
        if (current !== request) return;
        say(status, books.length ? '' : 'No matches. Try another title.');
        results.replaceChildren(...books.map(book => {
          const row = document.createElement('button');
          row.type = 'button';
          row.className = 'bp-result';
          row.textContent = [book.title || book.abs_id, book.author, book.release_year].filter(Boolean).join(' · ');
          row.addEventListener('click', () => attempt(row, status, () => choose(book)));
          return row;
        }));
      } catch (err) {
        if (current === request) say(status, err.message, 'error');
      }
    });
  }

  // ── Library book and Start reading ──
  const library = byId('library-dialog');
  let startAfterLinking = false;

  function chooseLibraryBook(start) {
    startAfterLinking = start;
    byId('library-hint').textContent = start
      ? 'Pick the copy you’re reading. It starts straight away.'
      : 'Pick the copy this entry belongs to.';
    openDialog('library-dialog');
    library.querySelector('form').requestSubmit();
  }

  async function startReading(bookId) {
    await bookApi(`${base}/start`);
    location.href = `/reading/book/${encodeURIComponent(bookId)}`;
  }

  setupPicker(
    library,
    query => bookApi(`/api/reading/library-search?q=${encodeURIComponent(query)}`, 'GET'),
    async book => {
      await bookApi(`${base}/link`, 'POST', { abs_id: book.abs_id });
      if (startAfterLinking) await startReading(book.abs_id);
      else location.reload();
    },
  );
  byId('choose-library')?.addEventListener('click', () => chooseLibraryBook(false));
  byId('start-reading').addEventListener('click', event => {
    if (ITEM.linkedBookId) attempt(event.target, feedback, () => startReading(ITEM.linkedBookId));
    else chooseLibraryBook(true);
  });

  byId('unlink-library')?.addEventListener('click', event => PKModal.confirm({
    title: 'Unlink this library book?',
    message: 'The book stays in your library and on your Want to Read list.',
    confirmLabel: 'Unlink',
    onConfirm: () => attempt(event.target, feedback, async () => {
      await bookApi(`${base}/link`, 'DELETE');
      location.reload();
    }),
  }));

  // ── Hardcover ──
  setupPicker(
    byId('hardcover-dialog'),
    async query => (await bookApi('/api/reading/tbr/search', 'POST', { query, provider: 'hardcover' })).results || [],
    async book => {
      const fields = { hardcover_book_id: book.hardcover_book_id, hardcover_slug: book.hardcover_slug };
      for (const name of ['cover_url', 'rating', 'page_count', 'release_year']) {
        if (book[name]) fields[name] = book[name];
      }
      await patch(fields);
      await bookApi('/api/reading/tbr/enrich').catch(() => { /* extra details are optional */ });
      location.reload();
    },
  );
  byId('unlink-hardcover')?.addEventListener('click', event => PKModal.confirm({
    title: 'Unlink from Hardcover?',
    message: 'The book stays on your Hardcover list and on your Want to Read list here.',
    confirmLabel: 'Unlink',
    onConfirm: () => attempt(event.target, byId('hardcover-dialog').querySelector('.bp-feedback'), async () => {
      await patch({ hardcover_book_id: null, hardcover_slug: null });
      location.reload();
    }),
  }));

  // ── Remove ──
  document.querySelectorAll('[data-remove]').forEach(button => button.addEventListener('click', () => attempt(
    button, byId('remove-dialog').querySelector('.bp-feedback'), async () => {
      await bookApi(base + (button.dataset.remove ? '?remove_from_hc=true' : ''), 'DELETE');
      location.href = '/reading/tbr';
    },
  )));
})();
