/* PageKeeper: choose a cover from Hardcover or an image link.
   Needs the #cover-picker-modal dialog and book-page.js. */

(function () {
    'use strict';

    const byId = id => document.getElementById(id);
    const dialog = byId('cover-picker-modal');
    const input = byId('cp-search-input');
    const results = byId('cp-results');
    const status = byId('cp-status');
    let save = null;
    let request = 0;

    function say(message, state) {
        status.textContent = message;
        status.dataset.state = state || '';
    }

    function resultCard(book) {
        const card = document.createElement('button');
        card.type = 'button';
        const image = document.createElement('img');
        image.src = book.cached_image;
        image.alt = '';
        image.addEventListener('error', () => card.remove());
        card.append(image, [book.title, book.author].filter(Boolean).join(', '));
        card.addEventListener('click', () => changeCover({
            source: 'hardcover', book_id: book.book_id, cached_image: book.cached_image, slug: book.slug
        }));
        return card;
    }

    async function search() {
        const query = input.value.trim();
        if (!query) return;
        const current = ++request;
        results.replaceChildren();
        say('Searching…');
        try {
            const data = await bookApi('/api/hardcover/cover-search?query=' + encodeURIComponent(query), 'GET');
            if (current !== request) return;
            const books = (data.results || []).filter(book => book.cached_image);
            say(books.length ? '' : 'No covers found.');
            results.replaceChildren(...books.map(resultCard));
        } catch (err) {
            if (current === request) say(err.message, 'error');
        }
    }

    /* choice = null removes the cover. */
    async function changeCover(choice) {
        const current = ++request;
        say('Saving…');
        try {
            showCover(await save(choice));
            if (current === request) dialog.close();
        } catch (err) {
            if (current === request) say(err.message, 'error');
        }
    }

    function showCover(url) {
        const placeholder = document.querySelector('.bp-cover-placeholder');
        let image = document.querySelector('.bp-cover > img');
        if (url) {
            if (!image) {
                image = document.createElement('img');
                image.alt = '';
                placeholder.before(image);
            }
            image.src = url;
        }
        image?.classList.toggle('hidden', !url);
        placeholder.classList.toggle('hidden', Boolean(url));
    }

    /* saveCover(choice) stores the choice and returns the new cover's address. */
    window.openCoverPicker = function (title, saveCover) {
        save = saveCover;
        openDialog('cover-picker-modal');
        input.value = title || '';
        search();
    };

    byId('cp-search-form').addEventListener('submit', event => {
        event.preventDefault();
        search();
    });
    byId('cp-custom-form').addEventListener('submit', event => {
        event.preventDefault();
        changeCover({ source: 'custom', url: byId('cp-custom-url').value.trim() });
    });
    byId('cp-remove').addEventListener('click', () => changeCover(null));
    dialog.addEventListener('close', () => {
        request += 1;
        results.replaceChildren();
        byId('cp-custom-url').value = '';
        say('');
    });
})();
