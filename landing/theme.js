// Light/dark theme for every page. One file, so all pages share one copy.
// Load it in <head> without defer/async: it must set data-theme before the
// first paint, or the page flashes the wrong theme.
// The choice lives in localStorage, so it carries over to the other pages
// and to other open tabs.
(function () {
    const KEY = 'theme';
    const getStored = function () { try { return localStorage.getItem(KEY); } catch (e) { return null; } };
    const setStored = function (v) { try { localStorage.setItem(KEY, v); } catch (e) { /* storage blocked (e.g. private mode) */ } };
    const apply = function (t) { document.documentElement.setAttribute('data-theme', t); };
    const current = function () { return document.documentElement.getAttribute('data-theme'); };

    let s = getStored();
    if (s !== 'light' && s !== 'dark') {
        s = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    apply(s);

    const toggle = function () {
        const next = current() === 'dark' ? 'light' : 'dark';
        apply(next);
        setStored(next);
    };

    // A listener instead of onclick="..." keeps the HTML free of inline
    // script, so a strict Content-Security-Policy (script-src 'self') works.
    document.addEventListener('DOMContentLoaded', function () {
        document.querySelectorAll('.theme-toggle').forEach(function (b) {
            b.addEventListener('click', toggle);
        });
    });

    window.addEventListener('storage', function (e) {
        if (e.key === KEY && (e.newValue === 'light' || e.newValue === 'dark')) {
            apply(e.newValue);
        }
    });
})();
