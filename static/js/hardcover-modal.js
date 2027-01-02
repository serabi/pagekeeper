/**
 * Hardcover Edition Picker Modal
 * Allows users to select which edition to use when linking a book to Hardcover.
 */

let hardcoverModalState;
let hardcoverRequest = 0;

function linkHardcover(event) {
    event.stopPropagation();
    const opener = event.currentTarget;
    const {bookId, title, linked} = opener.dataset;
    if (typeof closeActionPanel === 'function') closeActionPanel();
    hardcoverModalState = {bookId, bookTitle: title, opener};
    const modal = document.getElementById('hardcover-modal');
    document.getElementById('hc-unlink-btn').hidden = linked !== 'true';
    document.getElementById('hc-modal-title').textContent = linked === 'true' ? 'Edit Hardcover link' : 'Link to Hardcover';
    document.querySelector('#hc-error .hc-text-muted').hidden = false;
    document.getElementById('hc-url-fallback').style.display = 'none';
    modal.style.display = 'flex';
    modal.querySelector('.hc-modal-close').focus();
    resolveHardcoverBook();
}

function closeHardcoverModal() {
    hardcoverRequest++;
    document.getElementById('hardcover-modal').style.display = 'none';
    hardcoverModalState?.opener.focus();
    hardcoverModalState = null;
}

document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape' && hardcoverModalState) closeHardcoverModal();
});

function showHcState(state) {
    ['loading', 'found', 'manual', 'error'].forEach(function(s) {
        document.getElementById('hc-' + s).style.display = (s === state) ? 'block' : 'none';
    });
    document.getElementById('hc-link-btn').disabled = state !== 'found';
}

async function resolveHardcoverBook(input) {
    const request = ++hardcoverRequest;
    showHcState('loading');
    try {
        const params = new URLSearchParams({abs_id: hardcoverModalState.bookId});
        if (input) params.set('input', input);
        const resp = await fetch('/api/hardcover/resolve?' + params);
        const data = await resp.json();
        if (request !== hardcoverRequest) return;
        if (resp.ok && data.found) {
            displayBookWithEditions(data);
        } else if (!input && resp.status === 404) {
            showManualInput();
        } else {
            document.querySelector('#hc-error .hc-text-muted').hidden = resp.status === 400 && !input;
            document.getElementById('hc-error-msg').textContent = data.message || data.error || 'Book not found';
            showHcState('error');
        }
    } catch (err) {
        if (request !== hardcoverRequest) return;
        document.getElementById('hc-error-msg').textContent = 'Could not load Hardcover editions. Please try again.';
        showHcState('error');
    }
}

function showManualInput() {
    showHcState('manual');
    var searchInput = document.getElementById('hc-title-search');
    var urlInput = document.getElementById('hc-input');
    var resultsContainer = document.getElementById('hc-search-results');
    if (searchInput) {
        searchInput.value = hardcoverModalState.bookTitle || '';
        while (resultsContainer.firstChild) resultsContainer.removeChild(resultsContainer.firstChild);
    }
    if (urlInput) urlInput.value = '';
    if (searchInput && searchInput.value) {
        searchByTitle();
    } else if (searchInput) {
        searchInput.focus();
    }
}

function resolveManualInput() {
    const input = document.getElementById('hc-input').value.trim();
    if (input) resolveHardcoverBook(input);
}

function _setResultsMessage(container, text, className) {
    while (container.firstChild) container.removeChild(container.firstChild);
    var p = document.createElement('p');
    p.className = className;
    p.textContent = text;
    container.appendChild(p);
}

async function searchByTitle() {
    const request = ++hardcoverRequest;
    var searchInput = document.getElementById('hc-title-search');
    var query = searchInput ? searchInput.value.trim() : '';
    if (!query) return;

    var resultsContainer = document.getElementById('hc-search-results');
    _setResultsMessage(resultsContainer, 'Searching\u2026', 'hc-searching');

    try {
        var resp = await fetch('/api/hardcover/cover-search?query=' + encodeURIComponent(query));
        var data = await resp.json();
        if (request !== hardcoverRequest) return;
        if (!resp.ok || data.error) throw new Error('Search failed');
        while (resultsContainer.firstChild) resultsContainer.removeChild(resultsContainer.firstChild);

        if (!data.results || data.results.length === 0) {
            _setResultsMessage(resultsContainer, 'No results found. Try a different title or use the URL option below.', 'hc-no-results');
            return;
        }

        data.results.forEach(function(book) {
            var row = document.createElement('div');
            row.className = 'hc-search-result';
            row.onclick = function() { resolveHardcoverBook(book.book_id); };

            var img = document.createElement('img');
            img.className = 'hc-search-thumb';
            img.alt = '';
            if (book.cached_image) {
                img.addEventListener('error', function() { img.src = '/static/hardcover.svg'; }, { once: true });
            }
            img.src = book.cached_image || '/static/hardcover.svg';

            var info = document.createElement('div');
            info.className = 'hc-search-info';

            var title = document.createElement('div');
            title.className = 'hc-search-title';
            title.textContent = book.title || 'Unknown';

            var author = document.createElement('div');
            author.className = 'hc-search-author';
            author.textContent = book.author || '';

            var selectBtn = document.createElement('button');
            selectBtn.className = 'btn btn-sm btn-accent';
            selectBtn.type = 'button';
            selectBtn.textContent = 'Select';
            selectBtn.setAttribute('aria-label', 'Select ' + (book.title || 'book'));
            selectBtn.onclick = function(e) { e.stopPropagation(); resolveHardcoverBook(book.book_id); };

            info.appendChild(title);
            info.appendChild(author);
            row.appendChild(img);
            row.appendChild(info);
            row.appendChild(selectBtn);
            resultsContainer.appendChild(row);
        });
    } catch (err) {
        if (request !== hardcoverRequest) return;
        _setResultsMessage(resultsContainer, 'Search failed. Try again or use the URL option below.', 'hc-no-results');
    }
}

function toggleUrlFallback() {
    var row = document.getElementById('hc-url-fallback');
    row.style.display = row.style.display === 'none' ? 'block' : 'none';
    if (row.style.display !== 'none') {
        document.getElementById('hc-input').focus();
    }
}

function getFormatIcon(format) {
    var f = (format || '').toLowerCase();
    if (f.includes('audio') || f.includes('audible')) return '🎧';
    if (f.includes('hard')) return '📕';
    if (f.includes('paper') || f.includes('soft')) return '📖';
    if (f.includes('ebook') || f.includes('kindle') || f.includes('digital')) return '📱';
    return '📚';
}

function createSvgIcon(type) {
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');

    if (type === 'clock') {
        var circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
        circle.setAttribute('cx', '12');
        circle.setAttribute('cy', '12');
        circle.setAttribute('r', '10');
        var path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path.setAttribute('d', 'M12 6v6l4 2');
        svg.appendChild(circle);
        svg.appendChild(path);
    } else if (type === 'book') {
        var path1 = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path1.setAttribute('d', 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20');
        var path2 = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path2.setAttribute('d', 'M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z');
        svg.appendChild(path1);
        svg.appendChild(path2);
    }
    return svg;
}

function displayBookWithEditions(data) {
    hardcoverModalState.bookData = data;
    hardcoverModalState.selectedEditionId = null;
    document.getElementById('hc-title').textContent = data.title || 'Unknown Title';
    document.getElementById('hc-author').textContent = data.author || 'Unknown Author';

    var container = document.getElementById('hc-editions');
    while (container.firstChild) container.removeChild(container.firstChild);

    const linkedId = data.linked_edition_id ? String(data.linked_edition_id) : null;
    const usable = data.editions.filter(ed => ed.id && (ed.pages > 0 || ed.audio_seconds > 0));
    const preferred = usable.find(ed => data.progress_mode === 'seconds' ? ed.audio_seconds > 0 : !(ed.audio_seconds > 0));
    const preSelectId = linkedId || (data.progress_mode !== 'none' && preferred ? String(preferred.id) : null);
    const missing = linkedId && !usable.some(ed => String(ed.id) === linkedId);
    if (missing) {
        const notice = document.createElement('p');
        notice.className = 'hc-text-error';
        notice.textContent = 'The linked edition is unavailable. Select an edition to change the link.';
        container.appendChild(notice);
    }
    if (usable.length) {
        const sortedEditions = usable.sort((a, b) =>
            Number(String(b.id) === preSelectId) - Number(String(a.id) === preSelectId));

        sortedEditions.forEach(function(ed) {
            var edId = String(ed.id);
            var isSelected = (edId === preSelectId);
            var isLinked = (edId === linkedId);

            var div = document.createElement('label');
            div.className = 'hc-edition-option' + (isSelected ? ' selected' : '');
            div.dataset.editionId = ed.id;
            div.appendChild(editionRadio(div, isSelected));

            // Icon section
            var iconDiv = document.createElement('span');
            iconDiv.className = 'hc-edition-icon';
            iconDiv.textContent = getFormatIcon(ed.format);

            // Main content section
            var mainDiv = document.createElement('span');
            mainDiv.className = 'hc-edition-main';

            var formatSpan = document.createElement('span');
            formatSpan.className = 'hc-edition-format';
            formatSpan.textContent = ed.format || 'Unknown';

            // Add "Currently linked" badge if this is the linked edition
            if (isLinked) {
                var linkedBadge = document.createElement('span');
                linkedBadge.className = 'hc-edition-linked';
                linkedBadge.textContent = 'Linked';
                formatSpan.appendChild(linkedBadge);
            }

            var detailsDiv = document.createElement('span');
            detailsDiv.className = 'hc-edition-details';

            // Add duration or pages
            if (ed.audio_seconds && ed.audio_seconds > 0) {
                var hours = Math.floor(ed.audio_seconds / 3600);
                var mins = Math.floor((ed.audio_seconds % 3600) / 60);
                var durDetail = document.createElement('span');
                durDetail.className = 'hc-edition-detail';
                durDetail.appendChild(createSvgIcon('clock'));
                durDetail.appendChild(document.createTextNode(hours + 'h ' + mins + 'm'));
                detailsDiv.appendChild(durDetail);
            } else if (ed.pages && ed.pages > 0) {
                var pageDetail = document.createElement('span');
                pageDetail.className = 'hc-edition-detail';
                pageDetail.appendChild(createSvgIcon('book'));
                pageDetail.appendChild(document.createTextNode(ed.pages + ' pp'));
                detailsDiv.appendChild(pageDetail);
            }

            // Add year
            if (ed.year) {
                var yearDetail = document.createElement('span');
                yearDetail.className = 'hc-edition-detail';
                yearDetail.textContent = ed.year;
                detailsDiv.appendChild(yearDetail);
            }

            mainDiv.appendChild(formatSpan);
            mainDiv.appendChild(detailsDiv);

            div.appendChild(iconDiv);
            div.appendChild(mainDiv);
            container.appendChild(div);

            if (isSelected) {
                hardcoverModalState.selectedEditionId = ed.id;
            }
        });
    }

    // "No specific edition" option — always appended at the end
    var noneDiv = document.createElement('label');
    noneDiv.className = 'hc-edition-option hc-edition-none' + (!preSelectId ? ' selected' : '');
    noneDiv.dataset.editionId = '';
    noneDiv.appendChild(editionRadio(noneDiv, !preSelectId));

    var noneIcon = document.createElement('span');
    noneIcon.className = 'hc-edition-icon';
    noneIcon.textContent = '\u2014';

    var noneMain = document.createElement('span');
    noneMain.className = 'hc-edition-main';

    var noneFormat = document.createElement('span');
    noneFormat.className = 'hc-edition-format';
    noneFormat.textContent = 'No specific edition';

    var noneDetails = document.createElement('span');
    noneDetails.className = 'hc-edition-details';
    noneDetails.textContent = 'Track on Hardcover without progress sync';

    noneMain.appendChild(noneFormat);
    noneMain.appendChild(noneDetails);
    noneDiv.appendChild(noneIcon);
    noneDiv.appendChild(noneMain);
    container.appendChild(noneDiv);

    showHcState('found');
    document.getElementById('hc-link-btn').disabled = Boolean(missing);
}


function editionRadio(option, checked) {
    var radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'hardcover-edition';
    radio.value = option.dataset.editionId;
    radio.checked = checked;
    radio.addEventListener('change', function() { selectEdition(option); });
    return radio;
}

function selectEdition(div) {
    document.querySelectorAll('.hc-edition-option').forEach(function(el) {
        el.classList.remove('selected');
    });
    div.classList.add('selected');
    document.getElementById('hc-link-btn').disabled = false;
    hardcoverModalState.selectedEditionId = div.dataset.editionId || null;
}

async function linkSelectedEdition() {
    const state = hardcoverModalState;
    if (!state?.bookData || state.saving) return;
    state.saving = true;
    const data = state.bookData;
    document.getElementById('hc-link-btn').disabled = true;
    document.getElementById('hc-unlink-btn').disabled = true;
    try {
        const resp = await fetch('/link-hardcover/' + encodeURIComponent(state.bookId), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                book_id: data.book_id,
                edition_id: state.selectedEditionId,
                title: data.title,
                slug: data.slug,
                cached_image: data.cached_image || null
            })
        });
        const result = await resp.json();
        if (state !== hardcoverModalState) return;
        if (!resp.ok || !result.success) throw new Error(result.error || 'Failed to link book');
        closeHardcoverModal();
        reloadAfterReadingChange(result);
    } catch (err) {
        if (state !== hardcoverModalState) return;
        document.getElementById('hc-error-msg').textContent = err.message || 'Failed to link book';
        showHcState('error');
    } finally {
        state.saving = false;
        document.getElementById('hc-unlink-btn').disabled = false;
    }
}

function unlinkHardcover() {
    const bookId = hardcoverModalState.bookId;
    closeHardcoverModal();
    PKModal.confirm({
        title: 'Unlink Hardcover?',
        message: 'Stop syncing this book and cancel pending updates. Your PageKeeper journal and Hardcover history will be kept.',
        confirmLabel: 'Unlink',
        onConfirm: async function() {
            try {
                const resp = await fetch('/link-hardcover/' + encodeURIComponent(bookId), { method: 'DELETE' });
                if (!resp.ok || !(await resp.json()).success) throw new Error();
                location.reload();
            } catch (err) {
                PKModal.alert({ title: 'Could not unlink Hardcover', message: 'Please try again.' });
            }
        }
    });
}
