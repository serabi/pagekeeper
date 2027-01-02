/* PageKeeper — Reading Tab */

// Attach cover-fallback logic via event delegation (no inline onerror needed)
document.addEventListener('error', function (e) {
  const img = e.target;
  if (!img || !img.classList.contains('r-cover-img')) return;

  const fallbackId = (img.dataset.fallbackId || '').trim();
  if (fallbackId && !img.dataset.fallbackAttempted) {
    img.dataset.fallbackAttempted = '1';
    img.src = '/covers/' + encodeURIComponent(fallbackId) + '.jpg';
    return;
  }

  img.style.display = 'none';
  var placeholder = img.nextElementSibling;
  if (placeholder) {
    placeholder.classList.remove('hidden');
  }
}, true);

function initReadingPage(currentYear, activeTab) {
  const sectionsRoot = document.getElementById('reading-sections');
  if (!sectionsRoot) return;

  const cards = () => Array.from(sectionsRoot.querySelectorAll('.r-book-card'));
  const searchInput = document.getElementById('reading-search');
  const mobileSearchInput = document.getElementById('reading-search-mobile');
  const sortSelect = document.getElementById('reading-sort');
  const mobileSortSelect = document.getElementById('reading-sort-mobile');
  const formatSelects = ['reading-format', 'reading-format-mobile'].map(id => document.getElementById(id)).filter(Boolean);
  const filterChips = document.querySelectorAll('.r-filter-chip');
  const viewBtns = document.querySelectorAll('.r-view-btn');
  const resultsInfo = document.getElementById('results-info');
  const resultsText = document.getElementById('results-text');
  const emptyTab = document.getElementById('empty-tab');
  const sections = Array.from(sectionsRoot.querySelectorAll('.r-section'));
  const controlsModal = document.getElementById('reading-controls-modal');
  const controlsOpen = document.getElementById('reading-controls-open');
  const controlsClose = document.getElementById('reading-controls-close');
  const mainTabs = Array.from(document.querySelectorAll('.r-main-tab-btn'));
  const mainPanels = Array.from(document.querySelectorAll('.r-main-panel'));
  const statsShell = document.getElementById('reading-stats-shell');
  const statsYearSelect = document.getElementById('reading-stats-year');

  let activeFilter = 'all';
  let currentView = 'list';
  const desktopMedia = window.matchMedia('(min-width: 961px)');

  function setMainTab(tabName) {
    mainTabs.forEach(tab => {
      const active = tab.dataset.mainTab === tabName;
      tab.classList.toggle('active', active);
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    mainPanels.forEach(panel => {
      panel.hidden = panel.dataset.mainPanel !== tabName;
    });
  }

  mainTabs.forEach(tab => {
    tab.addEventListener('click', () => setMainTab(tab.dataset.mainTab));
  });
  setMainTab(activeTab || 'log');

  function syncSearchInputs(source) {
    const value = source ? source.value : '';
    if (searchInput && source !== searchInput) searchInput.value = value;
    if (mobileSearchInput && source !== mobileSearchInput) mobileSearchInput.value = value;
  }

  function syncSortInputs(source) {
    const value = source ? source.value : 'activity-desc';
    if (sortSelect && source !== sortSelect) sortSelect.value = value;
    if (mobileSortSelect && source !== mobileSortSelect) mobileSortSelect.value = value;
  }

  function showControlsModal() {
    if (controlsModal && !controlsModal.open) controlsModal.showModal();
  }

  function hideControlsModal() {
    controlsModal?.close();
  }

  filterChips.forEach(chip => {
    chip.addEventListener('click', () => {
      // If the chip has data-switch-tab, switch to that tab instead of filtering
      if (chip.dataset.switchTab) {
        setMainTab(chip.dataset.switchTab);
        return;
      }
      filterChips.forEach(item => {
        item.classList.remove('active');
        item.setAttribute('aria-selected', 'false');
      });
      chip.classList.add('active');
      chip.setAttribute('aria-selected', 'true');
      activeFilter = chip.dataset.filter;
      applyFiltersAndSort();
    });
  });

  var _filterTimer;
  [searchInput, mobileSearchInput].forEach(input => {
    if (!input) return;
    input.addEventListener('input', () => {
      syncSearchInputs(input);
      clearTimeout(_filterTimer);
      _filterTimer = setTimeout(applyFiltersAndSort, 150);
    });
  });

  [sortSelect, mobileSortSelect].forEach(select => {
    if (!select) return;
    select.addEventListener('change', () => {
      syncSortInputs(select);
      applyFiltersAndSort();
    });
  });

  formatSelects.forEach(select => {
    select.addEventListener('change', () => {
      formatSelects.forEach(other => { other.value = select.value; });
      applyFiltersAndSort();
    });
  });

  if (controlsOpen) controlsOpen.addEventListener('click', showControlsModal);
  if (controlsClose) controlsClose.addEventListener('click', hideControlsModal);
  if (controlsModal) {
    controlsModal.addEventListener('click', e => {
      if (e.target === controlsModal) hideControlsModal();
    });
  }

  function setView(view, persist) {
    const forcedView = desktopMedia.matches ? view : 'list';
    currentView = forcedView;
    sectionsRoot.classList.toggle('r-grid-view', forcedView === 'grid');
    viewBtns.forEach(btn => {
      btn.classList.toggle('active', btn.dataset.view === forcedView);
      btn.disabled = !desktopMedia.matches;
    });
    if (persist && desktopMedia.matches) {
      try { localStorage.setItem('pk-reading-view', forcedView); } catch (e) {}
    }
  }

  viewBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      setView(btn.dataset.view, true);
    });
  });

  try {
    const savedView = localStorage.getItem('pk-reading-view');
    setView(savedView === 'grid' ? 'grid' : 'list', false);
  } catch (e) {}
  if (!currentView) setView('list', false);

  const onDesktopChange = () => setView(currentView, false);
  if (desktopMedia.addEventListener) {
    desktopMedia.addEventListener('change', onDesktopChange);
  } else if (desktopMedia.addListener) {
    desktopMedia.addListener(onDesktopChange);
  }

  function compareCards(a, b) {
    const sortValue = sortSelect ? sortSelect.value : 'activity-desc';
    switch (sortValue) {
      case 'title-asc':
        return (a.dataset.title || '').localeCompare(b.dataset.title || '');
      case 'progress-desc':
        return (
          (parseFloat(b.dataset.progress) || 0) - (parseFloat(a.dataset.progress) || 0)
          || (a.dataset.title || '').localeCompare(b.dataset.title || '')
        );
      case 'finished-desc':
        return (
          (b.dataset.finished || '').localeCompare(a.dataset.finished || '')
          || (b.dataset.activity || '').localeCompare(a.dataset.activity || '')
          || (a.dataset.title || '').localeCompare(b.dataset.title || '')
        );
      case 'activity-desc':
      default:
        return (
          (b.dataset.activity || '').localeCompare(a.dataset.activity || '')
          || (b.dataset.finished || '').localeCompare(a.dataset.finished || '')
          || (parseFloat(b.dataset.progress) || 0) - (parseFloat(a.dataset.progress) || 0)
          || (a.dataset.title || '').localeCompare(b.dataset.title || '')
        );
    }
  }

  function activeFormat() {
    return formatSelects.length ? formatSelects[0].value : 'all';
  }

  function matchesFilters(card) {
    const format = activeFormat();
    const matchesFormat = format === 'all' || (card.dataset.type === 'ebook-only') === (format === 'ebook');
    return matchesFormat && (activeFilter === 'all' || card.dataset.status === activeFilter);
  }

  function getMatches(card, term) {
    const haystack = [
      (card.dataset.title || '').toLowerCase(),
      (card.dataset.author || '').toLowerCase(),
    ].join(' ');
    const matchesSearch = !term || haystack.includes(term);
    return matchesSearch && matchesFilters(card);
  }

  function rebuildFinishedSection(section) {
    const allCards = Array.from(section.querySelectorAll('.r-book-card'));
    section.querySelectorAll('.r-year-group').forEach(group => group.remove());
    const existingStack = section.querySelector('.r-book-stack');
    if (existingStack) existingStack.remove();

    if (allCards.length === 0) return;

    const byYear = new Map();
    allCards.forEach(card => {
      const year = card.dataset.year || 'Unknown';
      if (!byYear.has(year)) byYear.set(year, []);
      byYear.get(year).push(card);
    });

    Array.from(byYear.keys()).sort((a, b) => b.localeCompare(a)).forEach(year => {
      const group = document.createElement('div');
      group.className = 'r-year-group';
      group.dataset.yearGroup = year;

      const heading = document.createElement('div');
      heading.className = 'r-year-heading';
      const text = document.createElement('span');
      text.textContent = year;
      heading.appendChild(text);
      group.appendChild(heading);

      const stack = document.createElement('div');
      stack.className = 'r-book-stack';
      byYear.get(year).forEach(card => stack.appendChild(card));
      group.appendChild(stack);
      section.appendChild(group);
    });
  }

  function sortSection(section) {
    const allCards = Array.from(section.querySelectorAll('.r-book-card'));
    allCards.sort(compareCards);

    if (section.dataset.section === 'finished') {
      allCards.forEach(card => section.appendChild(card));
      rebuildFinishedSection(section);
      return;
    }

    let stack = section.querySelector('.r-book-stack');
    if (!stack) {
      stack = document.createElement('div');
      stack.className = 'r-book-stack';
      section.appendChild(stack);
    }
    allCards.forEach(card => stack.appendChild(card));
  }

  function applyFiltersAndSort() {
    const term = ((searchInput && searchInput.value) || '').toLowerCase().trim();
    let visibleCount = 0;
    let filterTotal = 0;

    cards().forEach(card => {
      if (matchesFilters(card)) {
        filterTotal++;
      }
    });

    sections.forEach(section => {
      sortSection(section);
      const sectionCards = Array.from(section.querySelectorAll('.r-book-card'));
      let sectionVisibleCount = 0;

      sectionCards.forEach(card => {
        const visible = getMatches(card, term);
        card.style.display = visible ? '' : 'none';
        if (visible) {
          visibleCount++;
          sectionVisibleCount++;
        }
      });

      if (section.dataset.section === 'finished') {
        section.querySelectorAll('.r-year-group').forEach(group => {
          const hasVisibleCards = Array.from(group.querySelectorAll('.r-book-card')).some(card => card.style.display !== 'none');
          group.style.display = hasVisibleCards ? '' : 'none';
        });
      }

      const emptyState = section.querySelector('.r-section-empty');
      if (emptyState) emptyState.hidden = sectionVisibleCount !== 0;
      section.style.display = sectionVisibleCount === 0 ? 'none' : '';
    });

    if (resultsInfo && resultsText) {
      if (term || activeFilter !== 'all' || activeFormat() !== 'all') {
        resultsInfo.hidden = false;
        resultsText.textContent = `Showing ${visibleCount} of ${filterTotal} books`;
      } else {
        resultsInfo.hidden = true;
      }
    }

    if (emptyTab) emptyTab.hidden = visibleCount !== 0;
    sectionsRoot.style.display = visibleCount === 0 ? 'none' : '';
  }

  syncSortInputs(sortSelect || mobileSortSelect);
  syncSearchInputs(searchInput || mobileSearchInput);
  applyFiltersAndSort();

  function updateGoalCard(stats, year) {
    const goalCount = document.getElementById('stats-goal-count');
    const goalLabel = document.getElementById('stats-goal-label');
    const goalProgress = document.getElementById('stats-goal-progress');
    const goalRing = document.querySelector('.r-goal-widget--stats .r-goal-ring circle:last-child');
    const yearLabel = document.getElementById('stats-year-label');
    const totalTracked = document.getElementById('stats-total-tracked');

    if (goalCount) {
      goalCount.textContent = stats.goal_target ? `${stats.goal_completed}/${stats.goal_target}` : '+';
    }
    if (goalLabel) {
      goalLabel.textContent = stats.goal_target ? `${year} goal` : 'Set goal';
    }
    if (goalProgress) {
      goalProgress.textContent = `${Math.round(stats.goal_percent || 0)}%`;
    }
    if (yearLabel) {
      yearLabel.textContent = year;
    }
    if (totalTracked) {
      totalTracked.textContent = `${stats.total_tracked} tracked books total`;
    }
    if (goalRing) {
      const dash = Math.min((stats.goal_percent || 0) * 1.257, 125.7);
      goalRing.setAttribute('stroke-dasharray', `${dash} 125.7`);
    }
  }

  function renderStatsChart(stats) {
    const chart = document.getElementById('stats-chart');
    if (!chart) return;
    const values = stats.monthly_finished || [];
    const labels = stats.monthly_labels || ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const maxValue = values.reduce((acc, value) => Math.max(acc, value), 0);

    chart.querySelectorAll('.r-stats-bar-group').forEach((group, idx) => {
      const value = values[idx] || 0;
      const fill = group.querySelector('.r-stats-bar-fill');
      const valueEl = group.querySelector('.r-stats-bar-value');
      const labelEl = group.querySelector('.r-stats-bar-label');
      if (fill) {
        fill.style.height = `${maxValue > 0 ? ((value / maxValue) * 100).toFixed(1) : 0}%`;
      }
      if (valueEl) valueEl.textContent = value;
      if (labelEl) labelEl.textContent = labels[idx] || '';
    });
  }

  function renderStats(stats) {
    const finished = document.getElementById('stats-books-finished');
    const current = document.getElementById('stats-currently-reading');
    const average = document.getElementById('stats-average-rating');
    if (finished) finished.textContent = stats.books_finished;
    if (current) current.textContent = stats.currently_reading;
    if (average) average.textContent = stats.average_rating == null ? '\u2014' : Number(stats.average_rating).toFixed(2);
    updateGoalCard(stats, stats.year);
    renderStatsChart(stats);
  }

  function loadStats(year) {
    return fetch(`/api/reading/stats/${year}`)
      .then(r => {
        if (!r.ok) throw new Error('Failed to load stats');
        return r.json();
      })
      .then(data => {
        renderStats(data);
      })
      .catch(err => console.debug('Stats load failed:', err));
  }

  if (statsYearSelect) {
    statsYearSelect.addEventListener('change', () => {
      const year = parseInt(statsYearSelect.value, 10) || currentYear;
      loadStats(year);
    });
  }

  // ── Goal modal ─────────────────────────────────────────────

  const goalCard = document.getElementById('goal-card');
  const goalModal = document.getElementById('goal-modal');
  const goalClose = document.getElementById('goal-modal-close');
  const goalCancel = document.getElementById('goal-cancel');
  const goalSave = document.getElementById('goal-save');
  const goalInput = document.getElementById('goal-input');

  function showModal()  { if (goalModal) goalModal.style.display = 'flex'; }
  function hideModal()  { if (goalModal) goalModal.style.display = 'none'; }

  if (goalCard) goalCard.addEventListener('click', showModal);
  if (goalClose) goalClose.addEventListener('click', hideModal);
  if (goalCancel) goalCancel.addEventListener('click', hideModal);
  if (goalModal) goalModal.addEventListener('click', e => { if (e.target === goalModal) hideModal(); });

  if (goalSave) {
    goalSave.addEventListener('click', () => {
      const activeYear = parseInt(statsYearSelect?.value, 10) || currentYear;
      const target = parseInt(goalInput?.value, 10);
      if (!target || target < 1) return;
      goalSave.disabled = true;
      fetch(`/api/reading/goal/${activeYear}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_books: target }),
      })
        .then(r => {
          if (!r.ok) throw new Error('Failed to save goal');
          return r.json();
        })
        .then(data => {
          if (data.success) {
            return loadStats(activeYear).then(() => {
              hideModal();
              goalSave.disabled = false;
            });
          }
          goalSave.disabled = false;
        })
        .catch(() => { goalSave.disabled = false; });
    });
  }

  if (statsShell && statsYearSelect) {
    loadStats(parseInt(statsYearSelect.value, 10) || currentYear);
  }
}


/* ═══════════════════════════════════════════
   TBR (Want to Read) Tab
   ═══════════════════════════════════════════ */

function initTbrTab(hcConfigured) {
  const grid = document.getElementById('tbr-grid');
  const emptyState = document.getElementById('tbr-empty');
  if (!grid) return;

  let _searchTimer = null;
  let _activeProvider = hcConfigured ? 'hardcover' : 'open_library';
  const _itemsById = {};  // TBR item lookup map

  /** Replace all children of el with a single text message paragraph. */
  function setStatusMessage(el, text, color) {
    while (el.firstChild) el.removeChild(el.firstChild);
    const p = document.createElement('p');
    p.style.cssText = 'font-size: 13px; padding: 8px; color: ' + (color || 'var(--color-text-muted)');
    p.textContent = text;
    el.appendChild(p);
  }

  // ── Load TBR items ──
  function loadTbrItems() {
    fetch('/api/reading/tbr')
      .then(r => r.json())
      .then(items => {
        grid.querySelectorAll('.r-tbr-card, .r-tbr-section-label, .r-tbr-section-divider, .r-tbr-section-hint').forEach(c => c.remove());
        // Rebuild lookup map
        Object.keys(_itemsById).forEach(k => delete _itemsById[k]);
        items.forEach(item => { _itemsById[item.id] = item; });

        if (!items.length) {
          if (emptyState) emptyState.hidden = false;
          updateTabBadge(0);
          return;
        }
        if (emptyState) emptyState.hidden = true;

        // Split into Up Next vs normal
        const upNext = items.filter(i => i.priority > 0);
        const rest = items.filter(i => !i.priority);

        const upNextLabel = document.createElement('div');
        upNextLabel.className = 'r-tbr-section-label';
        upNextLabel.textContent = upNext.length ? 'Up Next (' + upNext.length + ')' : 'Up Next';
        grid.appendChild(upNextLabel);

        if (upNext.length) {
          upNext.forEach(item => grid.appendChild(buildTbrCard(item)));
        } else {
          const hint = document.createElement('div');
          hint.className = 'r-tbr-section-hint';
          hint.textContent = 'Bookmark books to add them here';
          grid.appendChild(hint);
        }

        if (rest.length) {
          const divider = document.createElement('div');
          divider.className = 'r-tbr-section-divider';
          grid.appendChild(divider);

          const restLabel = document.createElement('div');
          restLabel.className = 'r-tbr-section-label';
          restLabel.textContent = 'Everything Else (' + rest.length + ')';
          grid.appendChild(restLabel);
        }
        rest.forEach(item => grid.appendChild(buildTbrCard(item)));
        updateTabBadge(items.length);

        // Kick off background enrichment if any items lack metadata
        const needsEnrich = items.some(i => !i.description && (i.hardcover_book_id || i.ol_work_key));
        if (needsEnrich) runBackfillEnrichment();
      })
      .catch(() => showToast('Failed to load TBR list'));
  }

  function runBackfillEnrichment() {
    fetch('/api/reading/tbr/enrich', { method: 'POST' })
      .then(r => r.json())
      .then(data => {
        if (data.success && data.enriched > 0) {
          // Reload to show enriched data
          loadTbrItems();
        }
      })
      .catch(e => console.warn('TBR enrichment failed:', e));
  }

  function updateTabBadge(count) {
    const tab = document.getElementById('tab-tbr');
    if (!tab) return;
    let badge = tab.querySelector('.r-tab-badge');
    if (count > 0) {
      if (!badge) {
        badge = document.createElement('span');
        badge.className = 'r-tab-badge';
        tab.appendChild(badge);
      }
      badge.textContent = count;
    } else if (badge) {
      badge.remove();
    }
  }

  function buildTbrCard(item) {
    const card = document.createElement('div');
    card.className = 'r-tbr-card' + (item.priority ? ' r-tbr-card--upnext' : '');
    card.dataset.tbrId = item.id;

    const cover = document.createElement('div');
    cover.className = 'r-tbr-card-cover';
    const empty = document.createElement('div');
    empty.className = 'r-tbr-card-cover-empty';
    empty.textContent = '\u{1F4D6}';
    empty.setAttribute('aria-hidden', 'true');
    cover.appendChild(empty);
    if (item.cover_url) {
      const img = document.createElement('img');
      img.alt = '';
      img.loading = 'lazy';
      empty.hidden = true;
      img.addEventListener('error', () => { img.remove(); empty.hidden = false; }, { once: true });
      img.src = item.cover_url;
      cover.appendChild(img);
    }

    // Up Next bookmark toggle
    const bookmarkBtn = document.createElement('button');
    bookmarkBtn.className = 'r-tbr-upnext-toggle' + (item.priority ? ' r-tbr-upnext-toggle--active' : '');
    bookmarkBtn.type = 'button';
    bookmarkBtn.title = item.priority ? 'Remove from Up Next' : 'Mark as Up Next';
    bookmarkBtn.setAttribute('aria-pressed', String(Boolean(item.priority)));
    const bSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    bSvg.setAttribute('viewBox', '0 0 16 16');
    bSvg.setAttribute('width', '16');
    bSvg.setAttribute('height', '16');
    if (item.priority) {
      bSvg.setAttribute('fill', 'currentColor');
      bSvg.removeAttribute('stroke');
    } else {
      bSvg.setAttribute('fill', 'none');
      bSvg.setAttribute('stroke', 'currentColor');
      bSvg.setAttribute('stroke-width', '1.5');
    }
    const bPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    bPath.setAttribute('d', 'M4 2h8v12l-4-3-4 3V2z');
    bSvg.appendChild(bPath);
    bookmarkBtn.appendChild(bSvg);
    bookmarkBtn.addEventListener('click', function(e) {
      e.stopPropagation();
      const newPriority = item.priority ? 0 : 1;
      fetch('/api/reading/tbr/' + item.id, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ priority: newPriority }),
      })
        .then(r => r.json())
        .then(data => { if (data.success) loadTbrItems(); })
        .catch(() => showToast('Failed to update priority'));
    });
    cover.appendChild(bookmarkBtn);

    card.appendChild(cover);

    const body = document.createElement('div');
    body.className = 'r-tbr-card-body';

    const title = document.createElement('a');
    title.className = 'r-tbr-card-title r-tbr-card-link';
    title.href = '/reading/tbr/' + encodeURIComponent(item.id);
    title.textContent = item.title;
    title.title = item.title;
    body.appendChild(title);

    if (item.author) {
      const author = document.createElement('div');
      author.className = 'r-tbr-card-author';
      author.textContent = item.author;
      body.appendChild(author);
    }

    // Compact info row: rating, pages, year
    const infoParts = [];
    if (item.rating != null) infoParts.push({ star: true, text: Number(item.rating).toFixed(1) });
    if (item.page_count) infoParts.push({ text: item.page_count + 'p' });
    if (item.release_year) infoParts.push({ text: String(item.release_year) });
    if (infoParts.length) {
      const infoRow = document.createElement('div');
      infoRow.className = 'r-tbr-card-info';
      infoParts.forEach(p => {
        const span = document.createElement('span');
        if (p.star) {
          const s = document.createElement('span');
          s.className = 'r-tbr-card-info-star';
          s.textContent = '\u2605';
          span.appendChild(s);
          span.appendChild(document.createTextNode(' ' + p.text));
        } else {
          span.textContent = p.text;
        }
        infoRow.appendChild(span);
      });
      body.appendChild(infoRow);
    }

    // Genre pills (first 2)
    const genres = item.genres || [];
    if (genres.length) {
      const genreRow = document.createElement('div');
      genreRow.className = 'r-tbr-card-genres';
      genres.slice(0, 2).forEach(g => {
        const pill = document.createElement('span');
        pill.className = 'r-tbr-card-genre-pill';
        pill.textContent = g;
        pill.title = g;
        genreRow.appendChild(pill);
      });
      body.appendChild(genreRow);
    }

    const meta = document.createElement('div');
    meta.className = 'r-tbr-card-meta';

    if (item.book_abs_id) {
      const lib = document.createElement('span');
      lib.className = 'r-tbr-badge r-tbr-badge--library';
      lib.textContent = 'In Library';
      meta.appendChild(lib);
    }

    const sourceBadge = document.createElement('span');
    sourceBadge.className = 'r-tbr-badge';
    const sourceLabels = {
      manual: 'Manual',
      open_library: 'Open Library',
      hardcover_search: 'Hardcover',
      hardcover_wtr: 'Want to Read',
      hardcover_list: item.hardcover_list_name || 'HC List',
    };
    sourceBadge.textContent = sourceLabels[item.source] || item.source;
    meta.appendChild(sourceBadge);
    body.appendChild(meta);
    card.appendChild(body);

    return card;
  }

  // ── Add Book Modal ──
  const addModal = document.getElementById('tbr-add-modal');
  const addBtn = document.getElementById('tbr-add-btn');
  const addClose = document.getElementById('tbr-add-close');
  const searchInput = document.getElementById('tbr-search-input');
  const searchResults = document.getElementById('tbr-search-results');
  const providerBtns = document.querySelectorAll('.r-tbr-provider-btn');

  function showAddModal() { if (addModal && !addModal.open) addModal.showModal(); }
  function hideAddModal() {
    addModal?.close();
    if (searchResults) while (searchResults.firstChild) searchResults.removeChild(searchResults.firstChild);
  }

  if (addBtn) addBtn.addEventListener('click', showAddModal);
  if (addClose) addClose.addEventListener('click', hideAddModal);
  addModal?.addEventListener('click', e => { if (e.target === addModal) hideAddModal(); });
  addModal?.addEventListener('close', () => {
    clearTimeout(_searchTimer);
    searchResults?.replaceChildren();
  });

  providerBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      providerBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _activeProvider = btn.dataset.provider;
      if (searchInput && searchInput.value.trim().length >= 2) {
        doSearch(searchInput.value.trim());
      }
    });
  });

  if (searchInput) {
    searchInput.addEventListener('input', () => {
      clearTimeout(_searchTimer);
      const q = searchInput.value.trim();
      if (q.length < 2) {
        if (searchResults) while (searchResults.firstChild) searchResults.removeChild(searchResults.firstChild);
        return;
      }
      _searchTimer = setTimeout(() => doSearch(q), 350);
    });
  }

  function doSearch(query) {
    const provider = _activeProvider;
    if (searchResults) setStatusMessage(searchResults, 'Searching...');

    fetch('/api/reading/tbr/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, provider }),
    })
      .then(r => r.json())
      .then(data => {
        if (!searchResults || !addModal?.open || searchInput?.value.trim() !== query || _activeProvider !== provider) return;
        while (searchResults.firstChild) searchResults.removeChild(searchResults.firstChild);
        if (!data.results || !data.results.length) {
          setStatusMessage(searchResults, 'No results found.', 'var(--color-text-faint)');
          return;
        }
        data.results.forEach(result => {
          searchResults.appendChild(buildSearchResult(result));
        });
      })
      .catch(() => {
        if (searchResults) setStatusMessage(searchResults, 'Search failed.', 'var(--color-error)');
      });
  }

  function buildSearchResult(result) {
    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'r-tbr-result';

    const cover = document.createElement('span');
    cover.className = 'r-tbr-result-cover';
    if (result.cover_url) {
      const img = document.createElement('img');
      img.src = result.cover_url;
      img.alt = '';
      img.loading = 'lazy';
      cover.appendChild(img);
    }
    el.appendChild(cover);

    const info = document.createElement('span');
    info.className = 'r-tbr-result-info';

    const title = document.createElement('span');
    title.className = 'r-tbr-result-title';
    title.textContent = result.title;
    info.appendChild(title);

    if (result.author) {
      const author = document.createElement('span');
      author.className = 'r-tbr-result-author';
      author.textContent = result.author;
      info.appendChild(author);
    }

    el.appendChild(info);

    el.addEventListener('click', () => {
      addFromSearchResult(result, el);
    });

    return el;
  }

  function addFromSearchResult(result, el) {
    el.disabled = true;
    fetch('/api/reading/tbr/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(result),
    })
      .then(r => r.json())
      .then(data => {
        if (data.success) {
          const added = document.createElement('span');
          added.className = 'r-tbr-result-added';
          added.textContent = data.created ? 'Added!' : 'Already on list';
          el.querySelector('.r-tbr-result-info')?.appendChild(added);

          el.style.opacity = '0.6';
          loadTbrItems();
        } else {
          throw new Error(data.error || 'Failed to add book');
        }
      })
      .catch(() => { el.disabled = false; showToast('Failed to add book'); });
  }

  // ── Manual entry ──
  const manualToggle = document.getElementById('tbr-manual-toggle');
  const manualForm = document.getElementById('tbr-manual-form');
  const manualAdd = document.getElementById('tbr-manual-add');

  if (manualToggle && manualForm) {
    manualToggle.addEventListener('click', () => {
      manualForm.hidden = !manualForm.hidden;
      manualToggle.textContent = manualForm.hidden ? 'Or add manually' : 'Hide manual entry';
    });
  }

  if (manualAdd) {
    manualAdd.addEventListener('click', () => {
      const title = document.getElementById('tbr-manual-title')?.value.trim();
      if (!title) return;
      const author = document.getElementById('tbr-manual-author')?.value.trim();
      const notes = document.getElementById('tbr-manual-notes')?.value.trim();

      fetch('/api/reading/tbr/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, author, notes }),
      })
        .then(r => r.json())
        .then(data => {
          if (data.success) {
            hideAddModal();
            loadTbrItems();
            showToast(data.created ? 'Added to list!' : 'Already on list');
          }
        })
        .catch(() => showToast('Failed to add book'));
    });
  }

  // ── Hardcover Import ──
  const importBtn = document.getElementById('tbr-import-btn');
  const importDropdown = document.getElementById('tbr-import-dropdown');
  const importWtr = document.getElementById('tbr-import-wtr');
  const importList = document.getElementById('tbr-import-list');

  if (importBtn && importDropdown) {
    importBtn.addEventListener('click', () => {
      importDropdown.classList.toggle('open');
    });
    document.addEventListener('click', e => {
      if (!e.target.closest('.r-tbr-import-menu')) {
        importDropdown.classList.remove('open');
      }
    });
  }

  if (importWtr) {
    importWtr.addEventListener('click', () => {
      importDropdown?.classList.remove('open');
      importWtr.textContent = 'Importing...';
      importWtr.disabled = true;
      fetch('/api/reading/tbr/import-hardcover', { method: 'POST' })
        .then(r => r.json())
        .then(data => {
          importWtr.textContent = 'Import Want to Read';
          importWtr.disabled = false;
          if (data.success) {
            showToast('Imported ' + data.imported + ' books (' + data.skipped + ' already on list)');
            loadTbrItems();
          } else {
            showToast(data.error || 'Import failed');
          }
        })
        .catch(() => {
          importWtr.textContent = 'Import Want to Read';
          importWtr.disabled = false;
          showToast('Import failed');
        });
    });
  }

  if (importList) {
    importList.addEventListener('click', () => {
      importDropdown?.classList.remove('open');
      showListPicker();
    });
  }

  // ── Hardcover List Picker ──
  const listModal = document.getElementById('tbr-list-modal');
  const listClose = document.getElementById('tbr-list-close');
  const listPicker = document.getElementById('tbr-list-picker');

  function showListPicker() {
    if (!listModal || !listPicker) return;
    if (!listModal.open) listModal.showModal();
    setStatusMessage(listPicker, 'Loading lists...');

    fetch('/api/reading/tbr/hardcover-lists')
      .then(r => r.json())
      .then(lists => {
        while (listPicker.firstChild) listPicker.removeChild(listPicker.firstChild);
        if (!lists.length) {
          setStatusMessage(listPicker, 'No lists found on Hardcover.', 'var(--color-text-faint)');
          return;
        }
        lists.forEach(lst => {
          const option = document.createElement('button');
          option.type = 'button';
          option.className = 'r-tbr-list-option';

          const name = document.createElement('span');
          name.className = 'r-tbr-list-name';
          name.textContent = lst.name;
          option.appendChild(name);

          const count = document.createElement('span');
          count.className = 'r-tbr-list-count';
          count.textContent = lst.books_count + ' books';
          option.appendChild(count);

          option.addEventListener('click', () => importFromList(lst.id, lst.name));
          listPicker.appendChild(option);
        });
      })
      .catch(() => {
        setStatusMessage(listPicker, 'Failed to load lists.', 'var(--color-error)');
      });
  }

  function hideListModal() { listModal?.close(); }

  if (listClose) listClose.addEventListener('click', hideListModal);
  if (listModal) listModal.addEventListener('click', e => { if (e.target === listModal) hideListModal(); });

  function importFromList(listId, listName) {
    hideListModal();
    showToast('Importing from "' + listName + '"...');

    fetch('/api/reading/tbr/import-hardcover-list', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ list_id: listId }),
    })
      .then(r => r.json())
      .then(data => {
        if (data.success) {
          showToast('Imported ' + data.imported + ' books from "' + data.list_name + '" (' + data.skipped + ' already on list)');
          loadTbrItems();
        } else {
          showToast(data.error || 'Import failed');
        }
      })
      .catch(() => showToast('Import failed'));
  }

  // ── Toast helper ──
  function showToast(message) {
    const existing = document.querySelector('.r-tbr-toast');
    if (existing) existing.remove();

    const toast = document.createElement('div');
    toast.className = 'r-tbr-toast';
    toast.textContent = message;
    document.body.appendChild(toast);
    setTimeout(() => {
      toast.style.transition = 'opacity 0.3s';
      toast.style.opacity = '0';
      setTimeout(() => toast.remove(), 300);
    }, 3000);
  }

  // ── TBR Filter Chips (Want to Read / In Library) ──
  const tbrFilterChips = document.querySelectorAll('[data-tbr-filter]');
  let activeTbrFilter = 'all';

  function applyTbrFilter() {
    const tbrGrid = document.getElementById('tbr-grid');
    const librarySection = document.getElementById('library-backlog-section');
    if (activeTbrFilter === 'all') {
      if (tbrGrid) tbrGrid.style.display = '';
      if (librarySection) librarySection.style.display = '';
    } else if (activeTbrFilter === 'want') {
      if (tbrGrid) tbrGrid.style.display = '';
      if (librarySection) librarySection.style.display = 'none';
    } else if (activeTbrFilter === 'library') {
      if (tbrGrid) tbrGrid.style.display = 'none';
      if (librarySection) librarySection.style.display = '';
    }
  }

  tbrFilterChips.forEach(chip => {
    chip.addEventListener('click', () => {
      tbrFilterChips.forEach(c => c.classList.remove('active'));
      chip.classList.add('active');
      activeTbrFilter = chip.dataset.tbrFilter;
      applyTbrFilter();
    });
  });

  // ── Library backlog card actions ──
  document.querySelectorAll('.r-library-start-btn').forEach(btn => {
    btn.addEventListener('click', function(e) {
      e.stopPropagation();
      const bookId = this.dataset.bookId;
      this.disabled = true;
      this.textContent = 'Starting...';
      fetch('/api/reading/book/' + encodeURIComponent(bookId) + '/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'active' }),
      })
        .then(r => r.json())
        .then(data => {
          if (data.success) {
            window.location.href = '/reading/book/' + encodeURIComponent(bookId);
          } else {
            showToast(data.error || 'Failed to start reading');
            this.disabled = false;
            this.textContent = 'Start Reading';
          }
        })
        .catch(() => {
          showToast('Failed to start reading');
          this.disabled = false;
          this.textContent = 'Start Reading';
        });
    });
  });

  document.querySelectorAll('.r-library-tbr-btn').forEach(btn => {
    btn.addEventListener('click', function(e) {
      e.stopPropagation();
      const bookId = this.dataset.bookId;
      this.disabled = true;
      this.textContent = 'Adding...';
      fetch('/api/reading/tbr/from-library', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ abs_id: bookId }),
      })
        .then(r => r.json())
        .then(data => {
          if (data.success) {
            this.textContent = 'Added';
            showToast(data.created ? 'Added to Want to Read' : 'Already on list');
            loadTbrItems();
          } else {
            showToast(data.error || 'Failed to add');
            this.disabled = false;
            this.textContent = '+ Want to Read';
          }
        })
        .catch(() => {
          showToast('Failed to add');
          this.disabled = false;
          this.textContent = '+ Want to Read';
        });
    });
  });

  // ── Load on tab activation ──
  let _loaded = false;
  const tbrTab = document.getElementById('tab-tbr');
  if (tbrTab) {
    tbrTab.addEventListener('click', () => {
      if (!_loaded) {
        loadTbrItems();
        _loaded = true;
      }
    });
    // If TBR tab is already active on page load (e.g. /reading/tbr), load immediately
    if (tbrTab.classList.contains('active')) {
      loadTbrItems();
      _loaded = true;
    }
  }
}
