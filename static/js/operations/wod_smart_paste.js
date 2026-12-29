/*
ARQUIVO: comportamentos da semana de WOD (Colar, Conferir, Pronto).

POR QUE ELE EXISTE:
- abre o editor na própria linha, leva o coach até a dúvida e evita envio duplo.

PONTOS CRITICOS:
- os dados e as regras ficam no servidor; aqui só há abertura, foco e espera.
- o HTMX troca #wod-week inteiro: os eventos são delegados no documento.
*/

(function () {
  var root = document.querySelector('.smart-paste-shell');
  if (!root) return;

  function pad(value) {
    return String(value).padStart(2, '0');
  }

  function bindSmartDateField(field) {
    if (!field || field.dataset.smartDateBound === 'true') return;
    field.dataset.smartDateBound = 'true';
    var includesYear = field.dataset.smartDateIncludeYear === 'true';
    var isHiddenField = field.type === 'hidden';
    if (!isHiddenField) {
      field.dataset.mask = 'date';
      field.dataset.yearDigits = includesYear ? '4' : '2';
    }
    if (!isHiddenField && window.OctoForms && typeof window.OctoForms.applyMaskedFields === 'function') {
      window.OctoForms.applyMaskedFields(field.parentNode || document);
    }

    var pickerId = field.dataset.pickerTarget || '';
    var picker = pickerId ? document.getElementById(pickerId) : null;
    var displayId = field.dataset.displayTarget || '';
    var display = displayId ? document.getElementById(displayId) : null;

    function formatDisplayValue(parts) {
      return includesYear
        ? pad(parts[2]) + '/' + pad(parts[1]) + '/' + parts[0]
        : pad(parts[2]) + '/' + pad(parts[1]);
    }

    function resolveClosestPickerYear(day, month) {
      var today = new Date();
      var currentYearCandidate = new Date(today.getFullYear(), Number(month) - 1, Number(day));
      var nextYearCandidate = new Date(today.getFullYear() + 1, Number(month) - 1, Number(day));
      var currentDistance = Math.abs(currentYearCandidate.getTime() - today.getTime());
      var nextDistance = Math.abs(nextYearCandidate.getTime() - today.getTime());
      return currentDistance <= nextDistance ? today.getFullYear() : today.getFullYear() + 1;
    }

    function syncFromPicker() {
      if (!picker || !picker.value) return;
      var parts = picker.value.split('-');
      if (parts.length !== 3) return;
      var formattedValue = formatDisplayValue(parts);
      field.value = formattedValue;
      if (display) display.textContent = formattedValue;
      field.dispatchEvent(new Event('input', { bubbles: true }));
      if (!isHiddenField) {
        field.dispatchEvent(new Event('blur', { bubbles: true }));
      }
    }

    function syncPickerFromText() {
      if (!picker) return;
      var normalized = String(field.value || '').replace(/\D/g, '');
      if (normalized.length < 4) return;
      var day = normalized.slice(0, 2);
      var month = normalized.slice(2, 4);
      var year = null;
      if (includesYear && normalized.length >= 8) {
        year = Number(normalized.slice(4, 8));
      }
      if (!year) {
        year = includesYear ? new Date().getFullYear() : resolveClosestPickerYear(day, month);
      }
      var candidate = new Date(year, Number(month) - 1, Number(day));
      if (
        candidate.getFullYear() === year &&
        candidate.getMonth() === Number(month) - 1 &&
        candidate.getDate() === Number(day)
      ) {
        picker.value = year + '-' + pad(month) + '-' + pad(day);
      }
    }

    if (picker) {
      picker.addEventListener('change', syncFromPicker);
      picker.addEventListener('keydown', function (event) {
        if ((event.key !== 'Enter' && event.key !== ' ') || typeof picker.showPicker !== 'function') return;
        try {
          picker.showPicker();
          event.preventDefault();
        } catch (error) {
          // Mantém a interação nativa quando o navegador não permite showPicker.
        }
      });
      if (!isHiddenField) {
        field.addEventListener('blur', syncPickerFromText);
      }
    }

    if (picker && picker.value) {
      syncFromPicker();
    } else if (display && field.value) {
      display.textContent = field.value;
    }
  }

  // ---------- Colar ----------

  function bindClipboard(form) {
    var field = form.querySelector('[name="source_text"]');
    var button = form.querySelector('[data-smart-paste-clipboard]');
    var status = form.querySelector('[data-smart-paste-clipboard-status]');
    if (!field || !button || !status) return;
    var manualHint = 'Cole direto no campo: toque e segure e escolha Colar, ou use o atalho do teclado.';

    function say(message) {
      status.textContent = message;
      status.hidden = false;
    }

    button.addEventListener('click', async function () {
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        field.focus();
        say(manualHint);
        return;
      }
      var previousValue = field.value;
      var start = field.selectionStart;
      var end = field.selectionEnd;
      button.disabled = true;
      try {
        var text = await navigator.clipboard.readText();
        if (!text.trim()) {
          say('Não há texto copiado. Copie o treino e tente de novo.');
        } else if (field.value !== previousValue) {
          say(manualHint);
        } else {
          field.focus();
          field.setRangeText(text, start, end, 'end');
          field.dispatchEvent(new Event('input', { bubbles: true }));
          status.hidden = true;
        }
      } catch (_) {
        field.focus();
        say(manualHint);
      } finally {
        button.disabled = false;
      }
    });
  }

  // ---------- Conferir ----------

  var editedLine = '';

  function markPending(form, pending) {
    form.toggleAttribute('data-pending-edit', pending);
    var send = root.querySelector('#wod-send-form button[type="submit"]');
    if (!send) return;
    var note = send.closest('.wod-week__bar').querySelector('p');
    if (pending && !send.disabled) {
      note.dataset.originalNote = note.textContent;
      note.setAttribute('role', 'status');
      note.textContent = 'Salve ou cancele a edição da linha antes de enviar.';
      send.disabled = true;
    } else if (!pending && note.hasAttribute('data-original-note')) {
      note.textContent = note.dataset.originalNote;
      note.removeAttribute('role');
      delete note.dataset.originalNote;
      send.disabled = false;
    }
  }

  function pendingEditor() {
    return root.querySelector('.wod-line-editor[data-pending-edit]');
  }

  function closeEditor() {
    var form = root.querySelector('.wod-line-editor');
    if (!form) return;
    var line = form.closest('[data-wod-line]');
    markPending(form, false);
    form.remove();
    line.querySelectorAll('[data-wod-line-hidden]').forEach(function (item) {
      item.hidden = false;
      item.removeAttribute('data-wod-line-hidden');
    });
    return line;
  }

  function openEditor(line) {
    closeEditor();
    var form = document.getElementById('wod-line-editor').content.firstElementChild.cloneNode(true);
    var position = line.dataset.wodLine.split('-');
    ['day_index', 'block_index', 'movement_index'].forEach(function (name, index) {
      form.querySelector('[name=' + name + ']').value = position[index];
    });
    var text = form.querySelector('[name=movement_label_raw]');
    var exercise = form.querySelector('[name=movement_slug]');
    text.value = line.dataset.text;
    exercise.value = line.dataset.slug;
    var chosenByCoach = false;
    exercise.addEventListener('change', function () { chosenByCoach = true; });
    // Trocar "lunges" por "burpees" sem tocar no exercício manteria o vídeo
    // antigo: o servidor reconhece de novo pelo texto.
    text.addEventListener('input', function () {
      if (!chosenByCoach) exercise.value = text.value === line.dataset.text ? line.dataset.slug : '';
    });
    function updatePending() {
      markPending(form, text.value !== line.dataset.text || exercise.value !== line.dataset.slug);
    }
    text.addEventListener('input', updatePending);
    exercise.addEventListener('change', updatePending);
    Array.from(line.children).forEach(function (item) {
      if (item.hidden) return;
      item.hidden = true;
      item.setAttribute('data-wod-line-hidden', '');
    });
    line.appendChild(form);
    if (window.htmx) window.htmx.process(form);
    // Numa dúvida, o que falta é o exercício; nas outras linhas, o texto.
    (line.dataset.slug ? text : exercise).focus({ preventScroll: true });
    // Salvar e Cancelar precisam aparecer inteiros acima da barra de ação,
    // que muda de altura conforme o aviso.
    var bar = root.querySelector('.wod-week__bar');
    if (bar) document.documentElement.style.scrollPaddingBottom = (bar.offsetHeight + 16) + 'px';
    form.scrollIntoView({ block: 'nearest' });
  }

  function focusLine(line) {
    var target = line && (line.querySelector('[data-wod-line-open]') || line);
    if (target) target.focus({ preventScroll: true });
  }

  document.addEventListener('click', function (event) {
    if (!root.contains(event.target)) return;
    var pending = pendingEditor();
    if (pending && !pending.contains(event.target) && event.target.closest('a, button')) {
      if (!window.confirm('Descartar a alteração que ainda não foi salva nesta linha?')) {
        event.preventDefault();
        pending.querySelector('[name=movement_label_raw]').focus();
        return;
      }
      closeEditor();
    }
    var opener = event.target.closest('[data-wod-line-open]');
    if (opener) {
      openEditor(opener.closest('[data-wod-line]'));
      return;
    }
    if (event.target.closest('[data-wod-line-cancel]')) {
      focusLine(closeEditor());
      return;
    }
    var firstDoubt = event.target.closest('[data-wod-first-doubt]');
    var doubt = firstDoubt && document.querySelector(firstDoubt.getAttribute('href'));
    if (doubt) {
      event.preventDefault();
      doubt.scrollIntoView({ block: 'center' });
      doubt.focus({ preventScroll: true });
    }
  });

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && event.target.closest && event.target.closest('.wod-line-editor')) {
      focusLine(closeEditor());
    }
  });

  // ---------- Espera e troca de tela ----------

  function busyButton(form) {
    return form.querySelector('button[data-busy-label]');
  }

  function setBusy(form, busy) {
    var button = busyButton(form);
    if (!button) return;
    if (!button.dataset.idleLabel) button.dataset.idleLabel = button.textContent;
    button.disabled = busy;
    button.textContent = busy ? button.dataset.busyLabel : button.dataset.idleLabel;
  }

  document.body.addEventListener('htmx:beforeRequest', function (event) {
    var form = event.target;
    if (!root.contains(form) || form.tagName !== 'FORM') return;
    var pending = pendingEditor();
    if (pending && pending !== form) {
      event.preventDefault();
      pending.querySelector('[name=movement_label_raw]').focus();
      return;
    }
    var line = form.closest('[data-wod-line]');
    editedLine = line ? line.dataset.wodLine : '';
    if (form.matches('.smart-paste-form')) root.querySelector('#wod-composer-alert').textContent = '';
    setBusy(form, true);
  });

  document.body.addEventListener('htmx:afterRequest', function (event) {
    var form = event.target;
    if (!form || form.tagName !== 'FORM' || !root.contains(form)) return;
    var navigating = event.detail.xhr && event.detail.xhr.getResponseHeader('HX-Redirect');
    if (!navigating) setBusy(form, false);
    if (!event.detail.successful) {
      var alertBox = form.matches('.smart-paste-form') && root.querySelector('#wod-composer-alert');
      var message = 'Não consegui falar com o servidor. Nada foi perdido; tente de novo.';
      if (alertBox) {
        alertBox.innerHTML = '<p class="wod-week__alert" role="alert"></p>';
        alertBox.firstChild.textContent = message;
      } else {
        window.alert(message);
      }
    }
  });

  document.body.addEventListener('htmx:afterSettle', function (event) {
    if (!event.target.matches || !event.target.matches('#wod-week')) return;
    var alertBox = root.querySelector('.wod-week__alert');
    if (alertBox) {
      alertBox.setAttribute('tabindex', '-1');
      alertBox.scrollIntoView({ block: 'center' });
      alertBox.focus({ preventScroll: true });
    } else if (editedLine) {
      focusLine(root.querySelector('[data-wod-line="' + editedLine + '"]'));
    }
    editedLine = '';
  });

  // Voltar do navegador pode restaurar a página com o botão ainda em espera.
  window.addEventListener('pageshow', function () {
    root.querySelectorAll('form').forEach(function (form) { setBusy(form, false); });
  });

  root.querySelectorAll('[data-smart-date-input]').forEach(bindSmartDateField);
  root.querySelectorAll('form.smart-paste-form').forEach(bindClipboard);
})();
