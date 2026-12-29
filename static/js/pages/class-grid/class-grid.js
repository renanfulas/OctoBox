/*
ARQUIVO: comportamento da pagina de grade de aulas.

POR QUE ELE EXISTE:
- retira do template a logica interativa pesada da grade.
- controla os calendários de consulta semanal e mensal. O planejador fica em planner.js.
*/

(function() {
  var dialog = document.getElementById('class-monthly-modal');
  var closeButton = document.getElementById('close-monthly-calendar');
  var monthlyRotationToggle = document.getElementById('toggle-monthly-rotation');
  var monthlyRotationPanel = document.getElementById('class-grid-weekend-rotation');

  function setMonthlyRotationVisibility(shouldShow) {
    if (!monthlyRotationPanel) {
      return;
    }

    monthlyRotationPanel.hidden = !shouldShow;
    if (monthlyRotationToggle) {
      monthlyRotationToggle.setAttribute('aria-expanded', shouldShow ? 'true' : 'false');
    }
  }

  if (monthlyRotationToggle) {
    monthlyRotationToggle.addEventListener('click', function() {
      var isExpanded = monthlyRotationToggle.getAttribute('aria-expanded') === 'true';
      setMonthlyRotationVisibility(!isExpanded);
    });
  }

  if (dialog && dialog.showModal) {
    document.querySelectorAll('[data-action="open-monthly-calendar"]').forEach(function(trigger) {
      trigger.addEventListener('click', function(event) {
        event.preventDefault();
        dialog.showModal();
      });
    });

    if (closeButton) {
      closeButton.addEventListener('click', function() {
        dialog.close();
      });
    }

    dialog.addEventListener('click', function(event) {
      var panel = dialog.querySelector('.class-monthly-modal-panel');
      if (panel && !panel.contains(event.target)) {
        dialog.close();
      }
    });

    // Só os erros da escala mensal reabrem o calendário.
    if (monthlyRotationPanel && !monthlyRotationPanel.hidden) {
      dialog.showModal();
      var firstFieldError = monthlyRotationPanel.querySelector('.form-error');
      var fieldWrapper = firstFieldError ? firstFieldError.closest('label') : null;
      var focusTarget = fieldWrapper ? fieldWrapper.querySelector('input, select, textarea') : null;
      if (focusTarget) {
        focusTarget.focus();
      }
    }
  }

  var weeklyDialog = document.getElementById('class-weekly-modal');
  var weeklyCloseButton = document.getElementById('close-weekly-modal');
  var weeklyFullView = document.getElementById('weekly-modal-full-view');
  var weeklyDayView = document.getElementById('weekly-modal-day-view');
  var weeklyModalTitle = document.getElementById('class-weekly-modal-title');
  var weeklyDayGrid = weeklyDayView ? weeklyDayView.querySelector('[data-slot="class-grid-weekly-modal-day-grid"]') : null;

  function setElementHidden(element, shouldHide) {
    if (!element) {
      return;
    }

    element.hidden = shouldHide;
  }

  function setWeeklyModalMode(mode) {
    var isDayMode = mode === 'day';

    setElementHidden(weeklyFullView, isDayMode);
    setElementHidden(weeklyDayView, !isDayMode);
  }

  function resetWeeklyModalDayView() {
    if (!weeklyDayGrid) {
      return;
    }

    weeklyDayGrid.replaceChildren();
  }

  function openWeeklyModal(mode, dayCard) {
    if (!weeklyDialog || !weeklyDialog.showModal) {
      return;
    }

    if (mode === 'day' && dayCard) {
      setWeeklyModalMode('day');
      resetWeeklyModalDayView();
      if (weeklyDayGrid) {
        var clone = dayCard.cloneNode(true);
        clone.classList.add('is-modal-clone');
        clone.classList.remove('is-interactive');
        clone.removeAttribute('role');
        clone.removeAttribute('tabindex');
        weeklyDayGrid.appendChild(clone);
      }
      var dayLabel = dayCard.querySelector('.eyebrow');
      var dayDate = dayCard.querySelector('strong');
      if (weeklyModalTitle) {
        weeklyModalTitle.textContent = (dayLabel ? dayLabel.textContent : '') + ' ' + (dayDate ? dayDate.textContent : '');
      }
    } else {
      setWeeklyModalMode('full');
      resetWeeklyModalDayView();
      if (weeklyModalTitle) {
        weeklyModalTitle.textContent = 'Grade Semanal';
      }
    }

    weeklyDialog.showModal();
  }

  document.querySelectorAll('[data-action="open-weekly-modal-full"]').forEach(function(trigger) {
    trigger.addEventListener('click', function(event) {
      if (event.target.closest('a, button') && event.target !== trigger) {
        return;
      }
      event.preventDefault();
      openWeeklyModal('full');
    });

    if (trigger.getAttribute('role') === 'button') {
      trigger.addEventListener('keydown', function(event) {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          openWeeklyModal('full');
        }
      });
    }
  });

  document.querySelectorAll('#weekly-board [data-day-date]').forEach(function(card) {
    card.addEventListener('click', function(event) {
      if (event.target.closest('a, button, form')) {
        return;
      }
      openWeeklyModal('day', card);
    });
    card.addEventListener('keydown', function(event) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openWeeklyModal('day', card);
      }
    });
  });

  if (weeklyCloseButton) {
    weeklyCloseButton.addEventListener('click', function() {
      setWeeklyModalMode('full');
      resetWeeklyModalDayView();
      weeklyDialog.close();
    });
  }

  if (weeklyDialog) {
    weeklyDialog.addEventListener('click', function(event) {
      var overflowToggle = event.target.closest('[data-action="toggle-weekly-day-overflow"]');
      if (overflowToggle) {
        var overflowNote = overflowToggle.closest('.weekly-day-overflow-note');
        var overflowList = overflowNote ? overflowNote.nextElementSibling : null;
        var isExpanded = overflowToggle.getAttribute('aria-expanded') === 'true';

        if (overflowList && overflowList.classList.contains('weekly-day-overflow-list')) {
          overflowList.hidden = isExpanded;
          overflowToggle.setAttribute('aria-expanded', isExpanded ? 'false' : 'true');
          overflowToggle.textContent = isExpanded ? 'Ver mais' : 'Ver menos';
        }

        event.preventDefault();
        return;
      }
    });

    weeklyDialog.addEventListener('click', function(event) {
      var panel = weeklyDialog.querySelector('.class-monthly-modal-panel');
      if (panel && !panel.contains(event.target)) {
        setWeeklyModalMode('full');
        resetWeeklyModalDayView();
        weeklyDialog.close();
      }
    });
    weeklyDialog.addEventListener('close', function() {
      setWeeklyModalMode('full');
      resetWeeklyModalDayView();
      if (weeklyModalTitle) {
        weeklyModalTitle.textContent = 'Grade Semanal';
      }
    });
  }
}());
