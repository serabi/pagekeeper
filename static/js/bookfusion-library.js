(function () {
    'use strict';

    const byId = id => document.getElementById(id);
    const library = document.querySelector('.bf-library');
    const search = library.querySelector('.bf-search');
    const review = byId('bf-review');
    const transfer = byId('bf-transfer');
    const send = byId('bf-send');
    const close = byId('bf-close');
    const selected = new Map();
    const completed = new Map();
    let pending;

    const thumbnails = window.IntersectionObserver && new IntersectionObserver(entries => {
        for (const entry of entries) {
            const placeholder = entry.target;
            if (!entry.isIntersecting || !placeholder.isConnected) continue;
            thumbnails.unobserve(placeholder);
            const image = new Image(46, 68);
            image.alt = '';
            image.onload = () => placeholder.replaceWith(image);
            image.src = placeholder.dataset.thumbnail;
        }
    });

    function observeThumbnails() {
        if (!thumbnails) return;
        thumbnails.disconnect();
        library.querySelectorAll('[data-thumbnail]').forEach(node => thumbnails.observe(node));
    }
    observeThumbnails();

    function selectionKey(input) {
        return JSON.stringify([input.dataset.source, input.value]);
    }

    function updateSelection() {
        if (!review) return;
        byId('bf-count').textContent = selected.size + ' selected';
        review.disabled = selected.size === 0;
        byId('bf-clear').hidden = !selected.size;
        for (const input of library.querySelectorAll('input[name=edition]')) {
            const result = completed.get(selectionKey(input));
            input.disabled = Boolean(result);
            input.checked = selected.has(selectionKey(input));
            input.closest('label').querySelector('.bf-result').textContent = result || '';
        }
    }

    library.addEventListener('change', event => {
        const input = event.target;
        if (input.name === 'source') {
            search.requestSubmit();
            return;
        }
        if (input.name !== 'edition' || !review) return;
        const key = selectionKey(input);
        if (input.checked) {
            const row = input.closest('label');
            selected.set(key, {
                key,
                source: input.dataset.source,
                edition_id: input.value,
                filename: input.dataset.filename,
                title: row.querySelector('strong').textContent,
                file: row.querySelector('.bf-file').textContent
            });
        } else {
            selected.delete(key);
        }
        updateSelection();
    });

    byId('bf-clear')?.addEventListener('click', () => {
        selected.clear();
        updateSelection();
    });

    async function browse(url) {
        if (pending) pending.abort();
        const controller = new AbortController();
        pending = controller;
        const feedback = byId('bf-feedback');
        feedback.textContent = 'Loading books…';
        try {
            const response = await fetch(url, { signal: controller.signal });
            const documentText = await response.text();
            const next = new DOMParser().parseFromString(documentText, 'text/html');
            if (!response.ok || !next.getElementById('bf-list') || Boolean(review) !== Boolean(next.getElementById('bf-review'))) {
                throw new Error('Library unavailable. Reload to check your settings and sign-in.');
            }
            if (pending !== controller) return;
            byId('bf-list').replaceWith(next.getElementById('bf-list'));
            observeThumbnails();
            const form = next.querySelector('.bf-search');
            search.elements.q.value = form.elements.q.value;
            search.elements.source.replaceWith(form.elements.source);
            url.searchParams.delete('refresh');
            history.replaceState(null, '', url);
            updateSelection();
            feedback.textContent = '';
            byId('bf-list').focus({ preventScroll: true });
            byId('bf-list').scrollIntoView({ block: 'start' });
        } catch (error) {
            if (error.name !== 'AbortError') feedback.textContent = 'Could not load the library. Reload to check your connection.';
        }
    }

    search.addEventListener('submit', event => {
        event.preventDefault();
        const url = new URL(search.action);
        url.searchParams.set('source', search.elements.source.value);
        url.searchParams.set('q', search.elements.q.value);
        browse(url);
    });

    library.addEventListener('click', event => {
        const link = event.target.closest('#bf-list a:not(.bf-pair)');
        if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        browse(new URL(link.href));
    });

    if (!review) return;

    review.addEventListener('click', () => {
        const queue = byId('bf-queue');
        queue.replaceChildren();
        for (const book of selected.values()) {
            const item = document.createElement('li');
            const file = document.createElement('span');
            file.textContent = book.file;
            book.status = document.createElement('span');
            item.append(book.title, file, book.status);
            queue.appendChild(item);
        }
        byId('bf-summary').textContent = 'Only these EPUBs will be sent. Reading progress stays separate.';
        close.textContent = 'Cancel';
        send.textContent = selected.size === 1 ? 'Send 1 book' : 'Send ' + selected.size + ' books';
        send.hidden = false;
        transfer.showModal();
    });

    transfer.addEventListener('cancel', event => {
        if (send.disabled) event.preventDefault();
    });
    close.addEventListener('click', () => transfer.close());

    async function upload(book) {
        const response = await fetch('/api/bookfusion/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ source: book.source, edition_id: book.edition_id, filename: book.filename })
        });
        const result = await response.json().catch(() => ({}));
        if (response.ok && result.status === 'sent') return 'Sent';
        if (response.ok && result.status === 'already_present') return 'Already in BookFusion';
        throw new Error(result.error || 'Could not confirm the upload. Check your connection.');
    }

    send.addEventListener('click', async () => {
        close.disabled = send.disabled = true;
        const summary = byId('bf-summary');
        const books = [...selected.values()];
        for (const [index, book] of books.entries()) {
            summary.textContent = 'Sending ' + (index + 1) + ' of ' + books.length + '…';
            book.status.className = '';
            book.status.textContent = 'Sending…';
            try {
                const result = await upload(book);
                book.status.textContent = result;
                completed.set(book.key, result);
                selected.delete(book.key);
            } catch (error) {
                book.status.textContent = error.message;
                book.status.className = 'bf-error';
            }
        }
        updateSelection();
        close.disabled = send.disabled = false;
        close.textContent = 'Close';
        send.textContent = 'Retry failed';
        send.hidden = !selected.size;
        summary.textContent = selected.size ? selected.size + ' failed. Check the details below.' : 'All selected books are in BookFusion.';
        close.focus();
    });
})();
