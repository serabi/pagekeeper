(function () {
    'use strict';

    const byId = id => document.getElementById(id);

    async function post(path, body) {
        const response = await fetch('/api/bookfusion/progress/' + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body || {})
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || 'BookFusion could not complete this request.');
        return data;
    }

    function setupAccount() {
        const connect = byId('bf-connect');
        const disconnect = byId('bf-disconnect');
        const device = byId('bf-device');
        const status = byId('bf-account-status');

        connect.addEventListener('click', async () => {
            connect.disabled = true;
            status.textContent = 'Requesting a device code…';
            try {
                const code = await post('device');
                byId('bf-device-code').textContent = code.user_code;
                device.hidden = false;
                status.textContent = 'Waiting for approval…';
                let interval = code.interval;
                while (true) {
                    await new Promise(resolve => setTimeout(resolve, interval * 1000));
                    const result = await post('poll');
                    if (result.status === 'connected') break;
                    if (result.status !== 'pending') throw new Error('Start a new connection.');
                    interval = result.interval;
                }
                connect.hidden = true;
                disconnect.hidden = false;
                status.textContent = 'Connected. Open a book’s Connections to link its EPUB.';
            } catch (err) {
                status.textContent = err.message;
            } finally {
                device.hidden = true;
                byId('bf-device-code').textContent = '';
                connect.disabled = false;
            }
        });

        disconnect.addEventListener('click', () => PKModal.confirm({
            title: 'Disconnect BookFusion progress?',
            message: 'This removes all progress links from PageKeeper. Your positions in both apps, saved highlights, and journal entries stay intact.',
            confirmLabel: 'Disconnect',
            onConfirm: async () => {
                disconnect.disabled = true;
                try {
                    await post('disconnect');
                    connect.hidden = false;
                    disconnect.hidden = true;
                    status.textContent = 'Progress disconnected.';
                } catch (err) {
                    status.textContent = err.message;
                } finally {
                    disconnect.disabled = false;
                }
            }
        }));
    }

    function setupBook(panel) {
        const bookId = panel.dataset.bookId;
        const status = byId('bf-progress-status');
        const unlink = byId('bf-unlink');
        const fromShortcut = location.hash === '#bf-progress';
        if (fromShortcut) {
            history.replaceState(history.state, '', location.pathname + location.search);
            openDialog('connections-dialog');
            panel.scrollIntoView({block: 'center'});
        }

        async function changeLink(action, body) {
            status.textContent = 'Saving…';
            try {
                await post(bookId + '/' + action, body);
                location.reload();
            } catch (err) {
                status.textContent = err.message;
            }
        }

        if (unlink) {
            unlink.addEventListener('click', () => PKModal.confirm({
                title: 'Unlink this edition?',
                message: 'Progress sync will stop for this book. Both apps will keep their current positions.',
                confirmLabel: 'Unlink',
                onConfirm: () => changeLink('unlink')
            }));
            return;
        }

        const show = byId('bf-show-search');
        if (!show) return;
        const confirmation = panel.dataset.ebookOnly === 'true'
            ? 'PageKeeper will track your reading progress from BookFusion.'
            : 'On the next sync, the app that is behind will move forward.';
        const editions = byId('bf-editions');
        const query = byId('bf-query');
        const results = byId('bf-results');
        const form = byId('bf-search');
        show.addEventListener('click', () => {
            editions.hidden = !editions.hidden;
            show.setAttribute('aria-expanded', String(!editions.hidden));
            show.textContent = editions.hidden ? 'Link EPUB' : 'Cancel';
            status.textContent = '';
            if (!editions.hidden) {
                query.select();
                if (query.value.trim()) form.requestSubmit();
            }
        });

        form.addEventListener('submit', async event => {
            event.preventDefault();
            const title = query.value.trim();
            const submit = form.querySelector('button');
            if (submit.disabled) return;
            results.replaceChildren();
            submit.disabled = true;
            status.textContent = 'Searching BookFusion…';
            try {
                const { books } = await post('search', { query: title });
                status.textContent = books.length ? '' : 'No matches. Try another title.';
                for (const book of books) {
                    const choice = document.createElement('button');
                    choice.type = 'button';
                    choice.className = 'bp-result';
                    choice.textContent = [book.title, book.author, book.filename, '#' + book.id].filter(Boolean).join(' · ');
                    choice.addEventListener('click', () => PKModal.confirm({
                        title: 'Link this BookFusion edition?',
                        message: choice.textContent + '. Confirm this is the same EPUB. ' + confirmation,
                        confirmLabel: 'Link EPUB',
                        onConfirm: () => changeLink('link', {
                            id: book.id, query: title, ebook: panel.dataset.ebook, audio: panel.dataset.audio
                        })
                    }));
                    results.appendChild(choice);
                }
            } catch (err) {
                status.textContent = err.message;
            } finally {
                submit.disabled = false;
            }
        });

        if (fromShortcut) show.click();
    }

    if (byId('bf-connect')) setupAccount();
    if (byId('bf-progress')) setupBook(byId('bf-progress'));
})();
