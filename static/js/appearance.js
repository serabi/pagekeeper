(() => {
    const key = 'pagekeeper.theme';
    const root = document.documentElement;
    try {
        root.dataset.theme = localStorage.getItem(key) || 'mocha';
    } catch {
        root.dataset.theme = 'mocha';
    }

    document.addEventListener('DOMContentLoaded', () => {
        const picker = document.getElementById('appearance-theme');
        const tint = document.querySelector('meta[name="theme-color"]');

        function apply(theme) {
            root.dataset.theme = theme || 'mocha';
            if (picker) {
                picker.value = root.dataset.theme;
                if (!picker.value) picker.value = root.dataset.theme = 'mocha';
            }
            tint.content = getComputedStyle(document.body).backgroundColor;
        }

        apply(root.dataset.theme);
        window.addEventListener('storage', event => {
            if (event.key === key) apply(event.newValue);
        });
        picker?.addEventListener('change', () => {
            apply(picker.value);
            try {
                localStorage.setItem(key, picker.value);
            } catch {
                document.getElementById('theme-help').textContent = 'Browser storage is unavailable. This theme applies only to this page.';
            }
        });
    });
})();
