/* Apply the fixed dark theme before the first paint. */
(function () {
  document.documentElement.dataset.theme = 'midnight';
  document.documentElement.style.setProperty('--accent', '#0000ee');
  document.documentElement.style.setProperty('--accent-2', '#0000ee');
})();
