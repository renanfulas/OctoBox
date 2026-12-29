/* Planejador recorrente. A previsão local antecede os limites e as duplicidades
   que o servidor verifica ao gerar a grade. Dias da semana seguem o Django (seg = 0). */
(function () {
  const form = document.querySelector('form[data-class-grid-planner]');
  if (!form) return;

  const fields = form.elements;
  const start = fields.namedItem('start_date');
  const end = fields.namedItem('end_date');
  const time = fields.namedItem('start_time');
  const duration = fields.namedItem('duration_minutes');
  const capacity = fields.namedItem('capacity');
  const sequence = fields.namedItem('sequence_count');
  const weekdays = Array.from(form.querySelectorAll('input[name="weekdays"]'));
  const summary = form.querySelector('.planner-summary');
  const first = summary.querySelector('[data-planner-first]');
  const last = summary.querySelector('[data-planner-last]');
  const total = summary.querySelector('[data-planner-total]');
  const times = summary.querySelector('[data-planner-times]');
  const dayMs = 86400000;
  const maxSpan = Number(form.dataset.maxInterval) * dayMs;
  const names = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];

  // Use dias civis em UTC para não deslocar o calendário em mudanças de fuso.
  function iso(day) {
    return new Date(day).toISOString().slice(0, 10);
  }

  function readDay(field) {
    if (!/^\d{2}\/\d{2}\/\d{4}$/.test(field.value)) return null;
    const value = field.value.split('/').reverse().join('-');
    const day = Date.parse(value + 'T00:00:00Z');
    return Number.isFinite(day) && !value.startsWith('0000') && iso(day) === value ? day : null;
  }

  function dayLabel(day) {
    return names[new Date(day).getUTCDay()] + ', ' + iso(day).slice(5).split('-').reverse().join('/');
  }

  function expandYear(field) {
    if (/^\d{2}\/\d{2}\/\d{2}$/.test(field.value)) {
      field.value = field.value.slice(0, 6) + '20' + field.value.slice(6);
    }
  }

  // Alguns motores exibem type=date como texto. Só nesses casos usamos
  // o diálogo local, com os mesmos limites e a mesma sincronização.
  function bindCalendarFallback() {
    const calendar = document.getElementById('planner-calendar');
    const heading = calendar.querySelector('h3');
    const month = calendar.querySelector('[data-month]');
    const grid = calendar.querySelector('[data-days]');
    const prev = calendar.querySelector('[data-prev]');
    const next = calendar.querySelector('[data-next]');
    const format = new Intl.DateTimeFormat('pt-BR', { month: 'long', year: 'numeric', timeZone: 'UTC' });
    let active;
    let cursor;

    function renderMonth(offset) {
      cursor.setUTCMonth(cursor.getUTCMonth() + offset, 1);
      cursor.setUTCHours(0, 0, 0, 0);
      const monthEnd = new Date(cursor).setUTCMonth(cursor.getUTCMonth() + 1);
      const min = active.min ? Date.parse(active.min) : Date.parse('0001-01-01');
      const max = active.max ? Date.parse(active.max) : Date.UTC(9999, 11, 31);
      prev.disabled = cursor.getTime() <= min;
      next.disabled = monthEnd > max;
      month.textContent = format.format(cursor);
      grid.replaceChildren();
      for (let i = 0; i < (cursor.getUTCDay() + 6) % 7; i++) {
        grid.append(document.createElement('span'));
      }
      for (let day = cursor.getTime(); day < monthEnd; day += dayMs) {
        const button = document.createElement('button');
        button.type = 'button';
        button.value = iso(day);
        button.textContent = new Date(day).getUTCDate();
        button.disabled = day < min || day > max;
        button.setAttribute('aria-label', button.value.split('-').reverse().join('/'));
        button.setAttribute('aria-pressed', String(button.value === active.value));
        grid.append(button);
      }
    }

    prev.addEventListener('click', () => renderMonth(-1));
    next.addEventListener('click', () => renderMonth(1));
    calendar.querySelector('[data-close]').addEventListener('click', () => calendar.close());
    grid.addEventListener('click', event => {
      if (!event.target.value) return;
      calendar.close();
      active.value = event.target.value;
      active.dispatchEvent(new Event('change', { bubbles: true }));
    });

    return picker => {
      picker.hidden = true;
      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'planner-calendar-open';
      trigger.setAttribute('aria-label', picker.getAttribute('aria-label'));
      trigger.setAttribute('aria-haspopup', 'dialog');
      picker.parentElement.append(trigger);
      trigger.addEventListener('click', () => {
        active = picker;
        heading.textContent = picker.getAttribute('aria-label');
        cursor = new Date(picker.value || picker.min || Date.now());
        renderMonth(0);
        calendar.showModal();
        const selected = grid.querySelector('[aria-pressed="true"]') || grid.querySelector('button:enabled');
        if (selected) selected.focus();
      });
    };
  }

  let fallback;
  const pickers = new Map();
  for (const field of [start, end]) {
    const picker = field.parentElement.querySelector('input[type="date"]');
    if (picker.type !== 'date') {
      fallback = fallback || bindCalendarFallback();
      fallback(picker);
    } else {
      picker.addEventListener('keydown', event => {
        if ((event.key === 'Enter' || event.key === ' ') && picker.showPicker) {
          try {
            picker.showPicker();
            event.preventDefault();
          } catch {
            // Mantém o teclado nativo caso o navegador não permita showPicker.
          }
        }
      });
    }
    pickers.set(field, picker);
    picker.parentElement.hidden = false;
    picker.addEventListener('change', () => {
      field.value = picker.value.split('-').reverse().join('/');
      refresh();
    });
  }

  function validateDay(field, day, message, editing) {
    if (day === null) {
      message = field.value ? field.dataset.dateInvalidMessage : 'Informe a ' + field.labels[0].textContent.toLowerCase() + '.';
    }
    const picker = pickers.get(field);
    const value = message ? '' : iso(day);
    if (picker.value !== value) picker.value = value;
    field.setCustomValidity(message);
    const visible = message && !(field === editing && field.value.length < 10);
    if (visible) field.setAttribute('aria-invalid', 'true');
    else field.removeAttribute('aria-invalid');
    form.querySelector('#' + field.id + '_error').textContent = visible ? message : '';
  }

  function validateDates(editing) {
    const from = readDay(start);
    const to = readDay(end);
    const max = from === null ? null : Math.min(from + maxSpan, Date.UTC(9999, 11, 31));
    const picker = pickers.get(end);
    picker.min = from === null ? '' : iso(from);
    picker.max = max === null ? '' : iso(max);
    let error = '';
    if (from !== null && to !== null) {
      if (to < from) error = 'A data final deve ser igual ou posterior à inicial.';
      else if (to > max) error = 'Escolha uma data até ' + iso(max).split('-').reverse().join('/') +
        ' (' + form.dataset.maxInterval + ' dias após o início).';
    }
    validateDay(start, from, '', editing);
    validateDay(end, to, error, editing);
    if (from === null || to === null || error) return null;
    return { from, to };
  }

  function dailySlots(count) {
    if (!time.validity.valid || !duration.validity.valid) return [];
    const [hour, minute] = time.value.split(':').map(Number);
    return Array.from({ length: count }, (_, i) => hour * 60 + minute + i * Number(duration.value));
  }

  function clockLabel(minutes) {
    const clock = new Date(minutes * 60000).toISOString().slice(11, 16);
    const offset = Math.floor(minutes / 1440);
    return offset ? clock + ' (+' + offset + (offset === 1 ? ' dia)' : ' dias)') : clock;
  }

  function refresh(editing) {
    const period = validateDates(editing);
    const selected = new Set(weekdays.filter(input => input.checked).map(input => Number(input.value)));
    const dates = [];
    if (period) {
      for (let day = period.from; day <= period.to; day += dayMs) {
        if (selected.has((new Date(day).getUTCDay() + 6) % 7)) dates.push(day);
      }
    }
    let warning = '';
    if (!selected.size) warning = 'Escolha pelo menos um dia da semana.';
    else if (period && !dates.length) warning = 'Nenhum dos dias marcados cai nesse período. Ajuste as datas ou os dias.';
    weekdays[0].setCustomValidity(warning);
    form.querySelector('#planner-weekdays-error').textContent = warning;
    summary.hidden = !period;
    if (!period) return;

    const count = Number(sequence.value) + 1;
    const lessons = count * dates.length;
    const slots = dailySlots(count);
    const schedule = count === 1 ? '1 horário por dia' : count + ' horários por dia';
    total.textContent = lessons === 1 ? '1 aula prevista' : lessons + ' aulas previstas';
    times.textContent = lessons ? [schedule, ...slots.map(clockLabel)].join(' · ') : '';
    first.hidden = !lessons;
    last.hidden = lessons <= 1;
    if (!lessons) return;
    first.querySelector('span').textContent = lessons === 1 ? 'Data da aula' : 'Primeira aula';
    first.querySelector('strong').textContent = dayLabel(dates[0]);
    // Uma sequência iniciada à noite pode terminar no dia seguinte.
    const offset = Math.floor((slots[slots.length - 1] || 0) / 1440);
    last.querySelector('strong').textContent = dayLabel(dates[dates.length - 1] + offset * dayMs);
  }

  function validateNumbers() {
    for (const input of [duration, capacity]) {
      input.setCustomValidity(input.value && Number(input.value) <= 0 ? 'Informe um valor maior que zero.' : '');
    }
  }

  form.addEventListener('input', event => {
    const field = event.target;
    if (field === duration || field === capacity) validateNumbers();
    if (field !== start && field !== end && field.validity.valid && field.hasAttribute('aria-invalid')) {
      field.removeAttribute('aria-invalid');
      const error = field.closest('.planner-field')?.querySelector('.form-error');
      if (error) error.textContent = '';
    }
    if ([start, end, time, duration, sequence].includes(field) || field.name === 'weekdays') refresh(field);
  });
  form.addEventListener('focusout', event => {
    const field = event.target;
    if (field === start || field === end) expandYear(field);
    if ([start, end, time, duration].includes(field)) refresh();
  });
  // Valida também Enter com o cursor no campo, antes de exibir o erro nativo.
  form.noValidate = true;
  form.addEventListener('submit', event => {
    expandYear(start);
    expandYear(end);
    validateNumbers();
    refresh();
    if (!form.reportValidity()) event.preventDefault();
  });

  const dialog = document.getElementById('planner-reset-dialog');
  const trigger = document.querySelector('[aria-controls="planner-reset-dialog"]');
  if (dialog && dialog.showModal && trigger) {
    trigger.hidden = false;
    trigger.addEventListener('click', () => dialog.showModal());
    dialog.querySelector('.planner-cancel').addEventListener('click', () => dialog.close());
  }
  const serverError = form.querySelector('.form-error:not(:empty)');
  if (serverError) {
    const invalid = form.querySelector('[aria-invalid="true"]');
    if (invalid) invalid.focus();
    else serverError.scrollIntoView({ block: 'center' });
  }
  refresh();
  window.addEventListener('pageshow', event => {
    if (event.persisted) refresh();
  });
})();
