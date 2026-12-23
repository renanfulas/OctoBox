/*
 * Tela de montagem do treino (app do treinador): abas dos dias, atalhos,
 * confirmação e espera do pedido em andamento. Sem JS a tela continua
 * funcionando pelos formulários; só a espera vira "Atualizar agora".
 */
(function () {
  var root = document.querySelector('[data-builder]');
  if (!root) {
    return;
  }

  var tabs = root.querySelectorAll('[data-day-tab]');
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      var ref = tab.getAttribute('data-day-tab');
      tabs.forEach(function (other) {
        other.setAttribute('aria-selected', other === tab ? 'true' : 'false');
      });
      root.querySelectorAll('[data-day-panel]').forEach(function (panel) {
        panel.hidden = panel.getAttribute('data-day-panel') !== ref;
      });
    });
  });

  var instruction = root.querySelector('textarea[name="instruction"]');
  root.querySelectorAll('[data-shortcut]').forEach(function (button) {
    button.addEventListener('click', function () {
      instruction.value = button.getAttribute('data-shortcut');
      instruction.focus();
    });
  });

  root.querySelectorAll('form[data-confirm]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      if (!window.confirm(form.getAttribute('data-confirm'))) {
        event.preventDefault();
      }
    });
  });

  var statusUrl = root.getAttribute('data-status-url');
  if (!statusUrl) {
    return;
  }
  var timer = window.setInterval(function () {
    window.fetch(statusUrl, { credentials: 'same-origin' })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (data && data.running === false) {
          window.clearInterval(timer);
          window.location.reload();
        }
      })
      .catch(function () {
        // Sem rede por um instante: a próxima consulta tenta de novo.
      });
  }, 3000);
})();
