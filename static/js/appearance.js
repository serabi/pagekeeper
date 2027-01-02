(() => {
    const key = 'pagekeeper.theme';
    const defaultTheme = 'macchiato';
    const root = document.documentElement;
    try {
        root.dataset.theme = localStorage.getItem(key) || defaultTheme;
    } catch {
        root.dataset.theme = defaultTheme;
    }

    document.addEventListener('DOMContentLoaded', () => {
        const picker = document.getElementById('appearance-theme');
        const tint = document.querySelector('meta[name="theme-color"]');

        function updateTint() {
            tint.content = getComputedStyle(document.body).backgroundColor;
        }

        function apply(theme) {
            root.dataset.theme = theme || defaultTheme;
            if (picker) {
                picker.value = root.dataset.theme;
                if (!picker.value) picker.value = root.dataset.theme = defaultTheme;
            }
            updateTint();
        }

        apply(root.dataset.theme);
        window.addEventListener('load', updateTint, { once: true });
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
