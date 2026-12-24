/*
 * Link de presente: segue direto para o pagamento.
 *
 * So' uma vez por aba: quem aperta "voltar" na Stripe ve a pagina com o botao,
 * em vez de ser jogado de novo para o pagamento. Robo de previa do WhatsApp
 * nao roda JavaScript, entao nunca abre checkout.
 */
(function () {
  'use strict';

  var form = document.querySelector('[data-natal-go]');
  if (!form) return;

  var key = 'curva-natal-2026:go:' + form.getAttribute('data-natal-code');
  try {
    if (window.sessionStorage.getItem(key)) return;
    window.sessionStorage.setItem(key, '1');
  } catch (error) { return; }

  window.setTimeout(function () {
    if (typeof form.requestSubmit === 'function') form.requestSubmit();
    else form.submit();
  }, 600);
})();
