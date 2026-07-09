/* Odin v2 — shared theme handling. Applies the saved light/dark theme on load
   and wires any #themeBtn toggle. Persisted in localStorage as 'odin-theme'. */
(function () {
  var saved = localStorage.getItem('odin-theme');
  if (saved) document.documentElement.dataset.theme = saved;

  function wire() {
    var btn = document.getElementById('themeBtn');
    if (!btn) return;
    btn.onclick = function () {
      var next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      localStorage.setItem('odin-theme', next);
    };
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', wire);
  } else {
    wire();
  }
})();
