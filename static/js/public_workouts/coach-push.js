/* Liga e desliga, neste aparelho, o aviso de treino finalizado (app do treinador). */
(function () {
  'use strict';

  var root = document.querySelector('[data-coach-push]');
  if (!root) return;

  var button = root.querySelector('button');
  var status = root.querySelector('[aria-live]');
  var token = root.querySelector('[name=csrfmiddlewaretoken]').value;
  var url = root.dataset.url;

  function say(text) { status.textContent = text; }

  if (!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)) {
    say(/iphone|ipad|ipod/i.test(navigator.userAgent)
      ? 'No iPhone, adicione à Tela de Início e abra pelo ícone para ativar os avisos.'
      : 'Este navegador não recebe avisos.');
    return;
  }

  function server(method, body) {
    return fetch(url, {
      method: method, credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
      body: body ? JSON.stringify(body) : undefined,
    }).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.json();
    });
  }

  function decodeKey(value) {
    var base64 = (value + '==='.slice((value.length + 3) % 4)).replace(/-/g, '+').replace(/_/g, '/');
    return Uint8Array.from(atob(base64), function (c) { return c.charCodeAt(0); });
  }

  var publicKey = '';
  var current = null;

  function paint(subscription) {
    current = subscription;
    button.hidden = false;
    button.disabled = false;
    button.textContent = subscription ? 'Desativar avisos' : 'Ativar avisos';
    say(subscription ? 'Avisos de treino ativos neste aparelho.' : 'Receba um aviso quando um aluno finalizar o treino.');
  }

  function registration() {
    return navigator.serviceWorker.register(root.dataset.sw, { scope: '/' })
      .then(function () { return navigator.serviceWorker.ready; });
  }

  function enable() {
    return Notification.requestPermission().then(function (permission) {
      if (permission !== 'granted') {
        say('Permissão de notificação negada. Libere nas configurações do navegador.');
        button.disabled = false;
        return;
      }
      return registration().then(function (reg) {
        return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: decodeKey(publicKey) });
      }).then(function (subscription) {
        return server('POST', { subscription: subscription.toJSON() }).then(function () { paint(subscription); });
      });
    });
  }

  function disable() {
    var endpoint = current.endpoint;
    return server('DELETE', { endpoint: endpoint })
      .then(function () { return current.unsubscribe(); })
      .then(function () { paint(null); });
  }

  button.addEventListener('click', function () {
    button.disabled = true;
    (current ? disable() : enable()).catch(function () {
      say('Não foi possível alterar os avisos agora. Tente de novo.');
      button.disabled = false;
    });
  });

  server('GET').then(function (config) {
    if (!config.configured) {
      say('Avisos ainda não configurados no servidor.');
      return;
    }
    publicKey = config.public_key;
    return registration()
      .then(function (reg) { return reg.pushManager.getSubscription(); })
      .then(function (subscription) {
        if (!subscription) return paint(null);
        return server('POST', { subscription: subscription.toJSON() }).then(function () { paint(subscription); });
      });
  }).catch(function () { say('Não foi possível verificar os avisos agora.'); });
})();
