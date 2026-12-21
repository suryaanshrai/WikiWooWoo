// External script (CSP script-src 'self'): applies saved theme before first paint.
(function () {
  var t = localStorage.getItem('wk_theme')
  var v = t === 'light' || t === 'dark' ? t : 'light dark'
  if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t)
  var m = document.querySelector('meta[name="color-scheme"]')
  if (m) m.setAttribute('content', v)
})()
