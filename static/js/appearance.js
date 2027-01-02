(() => {
    const root = document.documentElement;
    const defaults = { theme: 'macchiato', font: 'default' };

    function updateTint() {
        document.querySelector('meta[name="theme-color"]').content = getComputedStyle(document.body).backgroundColor;

        const icon = document.querySelector('.sidebar-brand .app-icon');
        const favicon = document.querySelector('link[rel="icon"]');
        if (!icon || !favicon) return;

        const style = getComputedStyle(icon);
        const book = icon.cloneNode(true);
        book.style.color = style.color;
        book.style.setProperty('--book-paper', style.getPropertyValue('--book-paper'));
        book.style.backgroundColor = 'var(--book-paper)';
        book.setAttribute('viewBox', '-13 -6 96 96');
        favicon.type = 'image/svg+xml';
        favicon.href = 'data:image/svg+xml,' + encodeURIComponent(book.outerHTML);
    }

    for (const [name, fallback] of Object.entries(defaults)) {
        const key = 'pagekeeper.' + name;
        try {
            root.dataset[name] = localStorage.getItem(key) || fallback;
        } catch {
            root.dataset[name] = fallback;
        }

        document.addEventListener('DOMContentLoaded', () => {
            const picker = document.getElementById('appearance-' + name);

            function apply(value) {
                root.dataset[name] = value || fallback;
                if (picker) {
                    picker.value = root.dataset[name];
                    if (!picker.value) picker.value = root.dataset[name] = fallback;
                }
                if (name === 'theme') updateTint();
            }

            apply(root.dataset[name]);
            window.addEventListener('storage', event => {
                if (event.key === key || event.key === null) apply(event.newValue);
            });
            picker?.addEventListener('change', () => {
                apply(picker.value);
                try {
                    localStorage.setItem(key, picker.value);
                } catch {
                    document.getElementById(name + '-help').textContent =
                        'Browser storage is unavailable. This ' + name + ' applies only to this page.';
                }
            });
        });
    }
    window.addEventListener('load', updateTint, { once: true });
})();
