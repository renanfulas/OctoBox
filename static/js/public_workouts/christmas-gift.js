/*
 * Pop-up do presente de Natal no app do aluno.
 *
 * Aparece ao abrir o app; se a pessoa nao compartilhar, volta mais 2 vezes,
 * com 2 dias de intervalo. Quem tocou em "Compartilhar" nao ve de novo. O
 * prazo final (30/12) e' decidido pelo servidor.
 */
(function () {
  'use strict';

  var MAX_SHOWS = 3;
  var INTERVAL_DAYS = 2;
  var dialog = document.querySelector('[data-natal]');
  if (!dialog || typeof dialog.showModal !== 'function') return;

  var key = 'curva-natal-2026:' + (dialog.getAttribute('data-natal-scope') || '');
  var share = dialog.querySelector('[data-natal-share]');

  function today() {
    var now = new Date();
    return Math.floor((now.getTime() - now.getTimezoneOffset() * 60000) / 86400000);
  }
  function read() {
    try { return JSON.parse(window.localStorage.getItem(key)) || {}; } catch (error) { return {}; }
  }
  function write(state) {
    try { window.localStorage.setItem(key, JSON.stringify(state)); } catch (error) { /* sem armazenamento */ }
  }
  function isDue(state) {
    if (state.shared) return false;
    if (!state.shows) return true;
    return state.shows < MAX_SHOWS && today() - state.lastDay >= INTERVAL_DAYS;
  }

  function open(shareUrl) {
    if (document.querySelector('dialog[open]')) return;
    share.href = shareUrl;
    dialog.showModal();
    var state = read();
    state.shows = (state.shows || 0) + 1;
    state.lastDay = today();
    write(state);
  }

  share.addEventListener('click', function () {
    var state = read();
    state.shared = true;
    write(state);
    window.setTimeout(function () { dialog.close(); }, 200);
  });
  dialog.querySelectorAll('[data-natal-close]').forEach(function (button) {
    button.addEventListener('click', function () { dialog.close(); });
  });
  dialog.addEventListener('click', function (event) {
    if (event.target === dialog) dialog.close();
  });

  if (!isDue(read())) return;
  window
    .fetch(dialog.getAttribute('data-natal-endpoint'), { credentials: 'same-origin', cache: 'no-store' })
    .then(function (response) { return response.ok ? response.json() : null; })
    .then(function (data) {
      if (data && data.active) window.setTimeout(function () { open(data.share_url); }, 700);
    })
    .catch(function () { /* offline: tenta na proxima abertura */ });
})();
