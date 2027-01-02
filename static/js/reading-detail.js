/* PageKeeper: individual book page */

(function () {
  'use strict';

  const BOOK = window.BOOK_PAGE;
  const ref = encodeURIComponent(BOOK.ref);
  const byId = id => document.getElementById(id);

  function longDate(value) {
    const date = new Date(value.length === 10 ? value + 'T00:00:00' : value);
    return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  }

  function say(status, message, state) {
    status.textContent = message || '';
    status.dataset.state = state || '';
  }

  // ── Cover ──
  const cover = byId('reading-cover-image');
  if (cover) {
    const nextCover = () => {
      const next = cover.dataset.fallbackCoverUrl ? 'fallbackCoverUrl' : 'kosyncCoverUrl';
      const url = cover.dataset[next];
      delete cover.dataset[next];
      if (url) {
        cover.src = url;
        return;
      }
      cover.classList.add('hidden');
      cover.nextElementSibling.classList.remove('hidden');
    };
    cover.addEventListener('error', nextCover);
    if (cover.complete && !cover.naturalWidth) nextCover();
  }

  // ── Tabs ──
  const tabs = [...document.querySelectorAll('.bp-tabs [role="tab"]')];

  function showTab(tab) {
    for (const other of tabs) {
      const selected = other === tab;
      other.setAttribute('aria-selected', String(selected));
      other.tabIndex = selected ? 0 : -1;
      byId(other.getAttribute('aria-controls')).hidden = !selected;
    }
    const url = new URL(location.href);
    url.searchParams.set('tab', tab.id.replace('tab-', ''));
    history.replaceState(history.state, '', url);
    setupClamps();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => showTab(tab));
    tab.addEventListener('keydown', event => {
      const target = {
        ArrowRight: tabs[(index + 1) % tabs.length],
        ArrowLeft: tabs[(index + tabs.length - 1) % tabs.length],
        Home: tabs[0],
        End: tabs[tabs.length - 1],
      }[event.key];
      if (!target) return;
      event.preventDefault();
      showTab(target);
      target.focus();
    });
  });

  // ── Highlight order ──
  const VIEW_KEY = 'pagekeeper-highlight-view';
  const viewButtons = document.querySelectorAll('[data-highlight-view]');

  function showHighlights(view) {
    viewButtons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.highlightView === view)));
    document.querySelectorAll('[data-highlight-list]').forEach(list => { list.hidden = list.dataset.highlightList !== view; });
    setupClamps();
  }

  viewButtons.forEach(button => button.addEventListener('click', () => {
    showHighlights(button.dataset.highlightView);
    try { localStorage.setItem(VIEW_KEY, button.dataset.highlightView); } catch { /* storage is off */ }
  }));
  try {
    if (viewButtons.length && localStorage.getItem(VIEW_KEY) === 'newest') showHighlights('newest');
  } catch { /* storage is off */ }

  // ── Rating ──
  const rating = byId('rating-stars');
  const clearRating = byId('clear-rating');

  function renderRating(value) {
    rating.dataset.rating = value;
    rating.querySelectorAll('.bp-star').forEach((star, index) => {
      const fill = value >= index + 1 ? 'full' : value >= index + 0.5 ? 'half' : '';
      if (fill) star.dataset.fill = fill;
      else delete star.dataset.fill;
    });
    rating.querySelectorAll('input').forEach(input => { input.checked = Number(input.value) === value; });
    clearRating.hidden = !value;
  }

  let ratingSave = Promise.resolve();
  let ratingRequest = 0;
  // Saves run in order, so quick arrow-key changes end on the last one chosen.
  function saveRating(value) {
    const saved = Number(rating.dataset.saved ?? rating.dataset.rating);
    rating.dataset.saved = saved;
    const request = ++ratingRequest;
    renderRating(value || 0);
    ratingSave = ratingSave.then(async () => {
      if (request !== ratingRequest) return;
      rating.setAttribute('aria-busy', 'true');
      try {
        const data = await bookApi(`/api/reading/book/${BOOK.id}/rating`, 'POST', { rating: value });
        rating.dataset.saved = data.rating || 0;
        if (request !== ratingRequest) return;
        renderRating(data.rating || 0);
        if (data.hardcover_error) setFeedback('Saved here, but not on Hardcover.', 'error');
        else setFeedback(data.hardcover_synced ? 'Rating saved here and on Hardcover.' : 'Rating saved.');
      } catch {
        if (request !== ratingRequest) return;
        renderRating(Number(rating.dataset.saved));
        setFeedback('Could not save the rating. Try again.', 'error');
      } finally {
        rating.removeAttribute('aria-busy');
      }
    });
  }

  rating.addEventListener('change', event => saveRating(Number(event.target.value)));
  clearRating.addEventListener('click', () => {
    byId('book-menu').close();
    saveRating(null);
  });

  // ── Progress ──
  byId('progress-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const save = event.target.querySelector('[type="submit"]');
    save.disabled = true;
    say(byId('progress-status'), 'Saving…');
    try {
      const percentage = Number(byId('manual-pct-input').value) / 100;
      const data = await bookApi(`/api/reading/book/${ref}/progress`, 'POST', { percentage });
      reloadAfterReadingChange(data);
    } catch (err) {
      say(byId('progress-status'), err.message, 'error');
    } finally {
      save.disabled = false;
    }
  });

  // ── Title and author ──
  const metadata = byId('metadata-form');

  async function saveMetadata(clear) {
    const title = clear ? null : byId('metadata-title-override').value.trim() || null;
    const author = clear ? null : byId('metadata-author-override').value.trim() || null;
    const status = byId('metadata-status');
    if (!title && !author && metadata.dataset.hasOverride !== 'true') {
      say(status, 'Enter a title or an author first.', 'error');
      return;
    }
    const buttons = metadata.querySelectorAll('.bp-actions button');
    buttons.forEach(button => { button.disabled = true; });
    say(status, 'Saving…');
    try {
      await bookApi(`/api/reading/book/${BOOK.id}/metadata-overrides`, 'POST', { title_override: title, author_override: author });
      location.reload();
    } catch (err) {
      buttons.forEach(button => { button.disabled = false; });
      say(status, err.message, 'error');
    }
  }

  metadata.addEventListener('submit', event => {
    event.preventDefault();
    saveMetadata(false);
  });
  byId('metadata-clear')?.addEventListener('click', () => saveMetadata(true));

  // ── Reading dates ──
  const dateInputs = { started_at: byId('started-at'), finished_at: byId('finished-at') };
  const sendDates = byId('hc-date-sync');
  const pullDates = byId('hc-date-pull');
  const datesStatus = byId('dates-status');
  const timeline = byId('journal-timeline');

  function setDatesBusy(busy) {
    for (const control of [...Object.values(dateInputs), sendDates, pullDates]) {
      if (control) control.disabled = busy;
    }
  }

  function renderDate(field, value) {
    const input = dateInputs[field];
    input.value = input.defaultValue = value || '';
    const line = document.querySelector(`[data-date-line="${field}"]`);
    line.hidden = !value;
    if (value) line.querySelector('span').textContent = longDate(value);

    const event = field === 'started_at' ? 'started' : 'finished';
    const item = timeline.querySelector(`[data-historical="false"][data-event="${event}"]`);
    if (!item) return;
    item.hidden = !value;
    if (!value) return;
    item.dataset.date = value;
    const shown = item.querySelector('.r-tl-date');
    if (shown) shown.textContent = longDate(value);
  }

  for (const [field, input] of Object.entries(dateInputs)) {
    input.addEventListener('change', async () => {
      setDatesBusy(true);
      try {
        const data = await bookApi(`/api/reading/book/${BOOK.id}/dates`, 'POST', { [field]: input.value || null });
        renderDate(field, data[field]);
        say(datesStatus, 'Saved.');
      } catch (err) {
        input.value = input.defaultValue;
        say(datesStatus, err.message, 'error');
      } finally {
        setDatesBusy(false);
      }
    });
  }

  async function syncDates(action, body) {
    setDatesBusy(true);
    say(datesStatus, action === 'pull' ? 'Getting dates…' : 'Sending dates…');
    try {
      const data = await bookApi(`/api/reading/book/${BOOK.id}/dates/${action}-hardcover`, 'POST', body);
      for (const [field, value] of Object.entries(data.dates || {})) {
        if (action === 'pull') renderDate(field, value);
      }
      say(datesStatus, data.message);
    } catch (err) {
      say(datesStatus, err.message, 'error');
    } finally {
      setDatesBusy(false);
    }
  }

  sendDates?.addEventListener('click', () => {
    const [started, finished] = Object.values(dateInputs).map(input => (input.value ? longDate(input.value) : 'blank'));
    const clears = started === 'blank' || finished === 'blank';
    PKModal.confirm({
      title: 'Send dates to Hardcover?',
      message: `Started: ${started}. Finished: ${finished}.`
        + (clears ? ' A blank date will clear that date on Hardcover.' : ' This replaces the dates on Hardcover.'),
      confirmLabel: 'Send dates',
      onConfirm: () => syncDates('sync', { clear_missing: clears }),
    });
  });
  pullDates?.addEventListener('click', () => PKModal.confirm({
    title: 'Use Hardcover’s dates?',
    message: 'This replaces the start and finish dates in PageKeeper.',
    confirmLabel: 'Use these dates',
    onConfirm: () => syncDates('pull', {}),
  }));

  // ── Journal ──
  const form = byId('journal-form');
  const entryBox = byId('journal-entry');
  const submitNote = byId('journal-submit');
  const cancelNote = byId('journal-cancel');
  let draftRevision = 0;
  entryBox.addEventListener('input', () => { draftRevision += 1; });

  function resetNote() {
    draftRevision += 1;
    delete form.dataset.editJournalId;
    submitNote.textContent = 'Add note';
    cancelNote.classList.add('hidden');
    entryBox.value = '';
  }

  const timelineItem = id => timeline.querySelector(`.r-tl-item[data-journal-id="${id}"]`);

  // The server returns entry_html already sanitized.
  function renderEntry(container, journal) {
    if (journal.entry_html) container.innerHTML = journal.entry_html;
    else container.textContent = journal.entry || '';
  }

  function noteNode(journal) {
    const item = byId('note-template').content.firstElementChild.cloneNode(true);
    item.dataset.journalId = item.querySelector('.r-tl-menu').dataset.journalId = journal.id;
    item.dataset.entry = journal.entry || '';
    if (journal.created_at) item.querySelector('.r-tl-date').textContent = longDate(journal.created_at);
    else item.querySelector('.r-tl-date').remove();
    renderEntry(item.querySelector('.r-tl-text'), journal);
    return item;
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const entry = entryBox.value.trim();
    if (!entry || submitNote.disabled) return;
    submitNote.disabled = true;
    const status = byId('journal-save-status');
    say(status);
    const savedRevision = draftRevision;
    const editing = form.dataset.editJournalId;
    try {
      const { journal } = editing
        ? await bookApi(`/api/reading/journal/${editing}`, 'PATCH', { entry })
        : await bookApi(`/api/reading/book/${BOOK.id}/journal`, 'POST', { entry });
      const item = editing && timelineItem(editing);
      if (item) {
        renderEntry(item.querySelector('.r-tl-text'), journal);
        item.dataset.entry = journal.entry;
      } else {
        byId('journal-empty')?.remove();
        timeline.prepend(noteNode(journal));
      }
      if (draftRevision === savedRevision) resetNote();
    } catch {
      say(status, 'Could not save the note. Try again.', 'error');
    } finally {
      submitNote.disabled = false;
    }
  });
  cancelNote.addEventListener('click', resetNote);

  function closeEntryMenus() {
    timeline.querySelectorAll('.r-tl-menu.open').forEach(menu => {
      menu.classList.remove('open');
      menu.querySelector('.r-tl-menu-trigger').setAttribute('aria-expanded', 'false');
    });
  }

  function editPastDate(item, journalId, eventType) {
    const label = item.querySelector('.r-tl-date');
    const change = document.createElement('input');
    change.type = 'date';
    change.value = item.dataset.date;
    change.setAttribute('aria-label', `Previous read ${eventType}`);
    label.replaceWith(change);
    change.addEventListener('change', async () => {
      if (!change.value) return;
      const value = change.value;
      change.disabled = true;
      try {
        await bookApi(`/api/reading/journal/${journalId}`, 'PATCH', { created_at: value });
        item.dataset.date = value;
        label.textContent = longDate(value);
      } catch (err) {
        PKModal.alert({ title: 'Could not update the date', message: err.message });
      } finally {
        change.replaceWith(label);
      }
    });
    change.addEventListener('blur', () => { if (!change.disabled) change.replaceWith(label); });
    change.focus();
  }

  function editEntry(item, journalId, eventType) {
    if (eventType === 'note') {
      draftRevision += 1;
      form.dataset.editJournalId = journalId;
      entryBox.value = item.dataset.entry;
      submitNote.textContent = 'Save note';
      cancelNote.classList.remove('hidden');
      form.scrollIntoView({ block: 'center' });
      entryBox.focus();
    } else if (item.dataset.historical === 'true') {
      editPastDate(item, journalId, eventType);
    } else {
      byId('reading-dates').open = true;
      const input = byId(eventType === 'started' ? 'started-at' : 'finished-at');
      input.scrollIntoView({ block: 'center' });
      input.focus();
    }
  }

  // Repeated start and finish entries are collapsed on the server, so deleting one can reveal another.
  async function refreshTimeline() {
    const response = await fetch(location.href).catch(() => null);
    if (!response?.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const fresh = page.getElementById('journal-timeline');
    if (fresh) timeline.replaceChildren(...fresh.childNodes);
  }

  function deleteEntry(journalId) {
    PKModal.confirm({
      title: 'Delete this entry?',
      message: 'It will be removed from your journal. This can’t be undone.',
      confirmLabel: 'Delete',
      confirmClass: 'btn btn-danger',
      onConfirm: async () => {
        try {
          const data = await bookApi(`/api/reading/journal/${journalId}`, 'DELETE');
          const item = timelineItem(journalId);
          item?.remove();
          if (form.dataset.editJournalId === String(journalId)) resetNote();
          if (data.cleared_field) renderDate(data.cleared_field, null);
          if (item?.dataset.event === 'started' || item?.dataset.event === 'finished') await refreshTimeline();
        } catch (err) {
          PKModal.alert({ title: 'Could not delete the entry', message: err.message });
        }
      },
    });
  }

  document.addEventListener('click', event => {
    const trigger = event.target.closest('.r-tl-menu-trigger');
    const wasOpen = trigger?.getAttribute('aria-expanded') === 'true';
    const choice = event.target.closest('.r-tl-menu [data-action]');
    closeEntryMenus();
    if (trigger && !wasOpen) {
      trigger.parentElement.classList.add('open');
      trigger.setAttribute('aria-expanded', 'true');
    }
    if (!choice) return;
    const menu = choice.closest('.r-tl-menu');
    const { journalId, journalEvent } = menu.dataset;
    if (choice.dataset.action === 'edit') {
      editEntry(menu.closest('.r-tl-item'), journalId, journalEvent);
    } else {
      menu.querySelector('.r-tl-menu-trigger').focus();
      deleteEntry(journalId);
    }
  });
  document.addEventListener('keydown', event => {
    const open = event.key === 'Escape' && timeline.querySelector('.r-tl-menu.open .r-tl-menu-trigger');
    if (!open) return;
    closeEntryMenus();
    open.focus();
  });

  // ── Book actions (main button, menu and Connections) ──
  const connections = byId('connections-dialog');

  function report(message, state) {
    if (connections.open) say(byId('connections-status'), message, state);
    else setFeedback(message, state);
  }

  async function run(path, body, done = reloadAfterReadingChange, busy = 'Saving…') {
    if (document.body.dataset.busy) return;
    document.body.dataset.busy = 'true';
    report(busy);
    try {
      const data = await bookApi(path, 'POST', body);
      report('');
      done(data);
    } catch (err) {
      report(err.message, 'error');
    } finally {
      delete document.body.dataset.busy;
    }
  }

  const actions = {
    'sync-now': () => run(`/api/sync-now/${ref}`, {}, reloadAfterReadingChange, 'Syncing…'),
    resume: () => run(`/api/resume/${ref}`),
    pause: () => run(`/api/pause/${ref}`),
    complete: () => PKModal.confirm({
      title: 'Mark complete?',
      message: 'This sets the book to 100% in every connected app.',
      confirmLabel: 'Mark complete',
      onConfirm: () => run(`/api/mark-complete/${ref}`, { delete: false }),
    }),
    dnf: () => PKModal.confirm({
      title: 'Mark as did not finish?',
      message: 'The book stops syncing. You can resume it any time.',
      confirmLabel: 'Mark DNF',
      onConfirm: () => run(`/api/dnf/${ref}`),
    }),
    clear: () => PKModal.confirmForm({
      title: 'Clear progress?',
      message: BOOK.hasProgressLink
        ? 'This sets the book back to the start and unlinks BookFusion. Your place in BookFusion stays the same.'
        : 'This sets the book back to the start in every connected app.',
      formAction: `/clear-progress/${ref}`,
      confirmLabel: 'Clear progress',
    }),
    delete: () => PKModal.confirmForm({
      title: 'Delete from PageKeeper?',
      message: 'This removes the book, its journal and its reading history from PageKeeper. The book itself stays in your other apps.',
      formAction: `/delete/${ref}`,
      confirmLabel: 'Delete',
      confirmClass: 'btn btn-danger',
    }),
    'want-to-read': () => run('/api/reading/tbr/from-library', { abs_id: BOOK.ref }, () => location.reload()),
    cover: () => openCoverPicker(BOOK.title, async choice => {
      const data = await bookApi(`/api/book/${BOOK.id}/cover`, choice ? 'POST' : 'DELETE', choice);
      return choice && data.cover_url;
    }),
    'refresh-highlights': () => run('/api/bookfusion/sync-book', { abs_id: BOOK.ref }, data => {
      if (data.new_highlights) location.reload();
      else report('No new highlights.');
    }, 'Checking BookFusion…'),
    'save-highlights': () => PKModal.confirm({
      title: 'Add highlights to your journal?',
      message: 'Highlights already in the journal are skipped.',
      confirmLabel: 'Add highlights',
      onConfirm: () => run('/api/bookfusion/save-journal', { abs_id: BOOK.ref }, data => {
        if (!data.saved) {
          report('Your highlights are already in the journal.');
          return;
        }
        showTab(byId('tab-journal'));
        location.reload();
      }),
    }),
    'send-to-bookfusion': () => PKModal.confirm({
      title: 'Send this EPUB to BookFusion?',
      message: `${BOOK.epub} will be uploaded to your BookFusion library.`,
      confirmLabel: 'Send EPUB',
      onConfirm: () => run('/api/bookfusion/upload', { abs_id: String(BOOK.id) }, () => location.reload(), 'Sending…'),
    }),
    realign: () => {
      const fresh = byId('fresh-transcript')?.checked;
      PKModal.confirm({
        title: 'Match audio and text?',
        message: fresh
          ? 'PageKeeper will transcribe the audio again. This can take a long time.'
          : 'This replaces the current match and may take several minutes.',
        confirmLabel: 'Start matching',
        onConfirm: () => run(`/api/realign/${ref}${fresh ? '?fresh=1' : ''}`, {}, () => location.reload()),
      });
    },
    hardcover: button => linkHardcover({ currentTarget: button, preventDefault() {}, stopPropagation() {} }),
    grimmory: () => openGrimmoryModal(BOOK.ref, BOOK.title),
    storyteller: () => openStorytellerModal(BOOK.ref, BOOK.title),
  };
  const OPENS_ITS_OWN_WINDOW = ['hardcover', 'grimmory', 'storyteller'];

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-action]');
    const action = button && actions[button.dataset.action];
    if (!action || button.closest('.r-tl-menu')) return;
    if (byId('book-menu').open) byId('book-menu').close();
    if (OPENS_ITS_OWN_WINDOW.includes(button.dataset.action)) connections.close();
    action(button);
  });
})();
