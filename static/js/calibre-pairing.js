(function () {
    'use strict';

    const form = document.getElementById('calibre-selection');
    const button = form.querySelector('button[name=action]');
    const notice = document.getElementById('calibre-relink');

    function updateAction() {
        if (button.hasAttribute('aria-disabled')) return;
        const pairing = Boolean(form.elements.audiobook_id?.value);
        const sending = form.elements.send_bookfusion?.checked;
        if (notice) notice.hidden = !pairing;
        if (pairing) {
            button.textContent = sending ? 'Send and pair' : 'Pair with audiobook';
        } else if (button.dataset.saved === '1') {
            button.textContent = sending ? 'Check and send' : 'Check saved EPUB';
        } else {
            button.textContent = sending ? 'Send and track' : 'Track ebook';
        }
    }

    form.addEventListener('submit', event => {
        if (button.hasAttribute('aria-disabled')) {
            event.preventDefault();
            return;
        }
        button.setAttribute('aria-disabled', 'true');
        button.textContent = 'Saving…';
    });
    form.addEventListener('change', updateAction);
    window.addEventListener('pageshow', () => {
        button.removeAttribute('aria-disabled');
        updateAction();
    });
    updateAction();
})();
