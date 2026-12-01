(function (root) {
  'use strict';

  function validDay(day) {
    if (typeof day !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
    const value = new Date(`${day}T12:00:00Z`);
    return Number.isFinite(value.getTime()) && value.toISOString().slice(0, 10) === day;
  }

  function calendarMonthCells(year, month, days = []) {
    const available = new Set(days.filter(validDay));
    const first = new Date(Date.UTC(year, month, 1, 12));
    const offset = (first.getUTCDay() + 6) % 7;
    const count = new Date(Date.UTC(year, month + 1, 0, 12)).getUTCDate();
    return Array.from({ length: 42 }, (_, index) => {
      const number = index - offset + 1;
      if (number < 1 || number > count) return null;
      const day = `${String(year).padStart(4, '0')}-${String(month + 1).padStart(2, '0')}-${String(number).padStart(2, '0')}`;
      return { day, number, available: available.has(day) };
    });
  }

  function createCalendarModel(days, anchor) {
    const available = [...new Set(days.filter(validDay))].sort();
    const allowed = new Set(available);
    const initial = allowed.has(anchor) ? anchor : available[0] || '';
    const model = {
      days: available,
      year: initial ? Number(initial.slice(0, 4)) : 2000,
      month: initial ? Number(initial.slice(5, 7)) - 1 : 0,
      draft: initial,
      choose(day) {
        if (!allowed.has(day)) return false;
        this.draft = day;
        this.year = Number(day.slice(0, 4));
        this.month = Number(day.slice(5, 7)) - 1;
        return true;
      },
      setMonth(year, month) {
        const value = new Date(Date.UTC(year, month, 1, 12));
        this.year = value.getUTCFullYear();
        this.month = value.getUTCMonth();
        this.draft = '';
      },
      commit() { return allowed.has(this.draft) ? this.draft : null; },
    };
    return model;
  }

  function mountCaptureCalendar({ trigger, getDays, getAnchor, onApply }) {
    const dialog = document.createElement('dialog');
    dialog.id = 'capture-calendar';
    dialog.className = 'capture-calendar';
    dialog.setAttribute('aria-labelledby', 'capture-calendar-title');
    dialog.innerHTML = `
      <h2 id="capture-calendar-title">Choisir un jour</h2>
      <p class="capture-calendar__help">Les jours en gras contiennent des médias.</p>
      <div class="capture-calendar__month-controls">
        <button id="capture-calendar-previous" type="button" class="icon-button" aria-label="Mois précédent">‹</button>
        <select id="capture-calendar-month" aria-label="Mois"></select>
        <select id="capture-calendar-year" aria-label="Année"></select>
        <button id="capture-calendar-next" type="button" class="icon-button" aria-label="Mois suivant">›</button>
      </div>
      <div class="capture-calendar__weekdays" aria-hidden="true"><span>Lun</span><span>Mar</span><span>Mer</span><span>Jeu</span><span>Ven</span><span>Sam</span><span>Dim</span></div>
      <div id="capture-calendar-days" class="capture-calendar__days" aria-label="Jours du mois"></div>
      <p id="capture-calendar-selection" class="capture-calendar__selection" aria-live="polite"></p>
      <div class="capture-calendar__actions">
        <button id="capture-calendar-cancel" class="button button--outline button--compact" type="button">Annuler</button>
        <button id="capture-calendar-apply" class="button button--primary button--compact" type="button">OK</button>
      </div>`;
    document.body.append(dialog);
    const month = dialog.querySelector('#capture-calendar-month');
    const year = dialog.querySelector('#capture-calendar-year');
    const grid = dialog.querySelector('#capture-calendar-days');
    const apply = dialog.querySelector('#capture-calendar-apply');
    const previous = dialog.querySelector('#capture-calendar-previous');
    const next = dialog.querySelector('#capture-calendar-next');
    const selected = dialog.querySelector('#capture-calendar-selection');
    const formatter = new Intl.DateTimeFormat('fr-FR', { dateStyle: 'long', timeZone: 'UTC' });
    let model = null;
    const format = (day) => formatter.format(new Date(`${day}T12:00:00Z`));
    for (let index = 0; index < 12; index += 1) {
      const label = new Intl.DateTimeFormat('fr-FR', { month: 'long', timeZone: 'UTC' }).format(new Date(Date.UTC(2000, index, 1)));
      month.append(new Option(label, String(index)));
    }
    function render() {
      if (!model) return;
      month.value = String(model.month);
      year.value = String(model.year);
      grid.replaceChildren();
      calendarMonthCells(model.year, model.month, model.days).forEach((cell) => {
        if (!cell) {
          const blank = document.createElement('span');
          blank.setAttribute('aria-hidden', 'true');
          grid.append(blank);
          return;
        }
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `capture-calendar__day${cell.available ? ' has-media' : ''}`;
        button.textContent = String(cell.number);
        button.dataset.day = cell.day;
        button.disabled = !cell.available;
        button.setAttribute('aria-label', `${format(cell.day)}${cell.available ? ', médias disponibles' : ', aucun média'}`);
        button.setAttribute('aria-pressed', String(cell.day === model.draft));
        grid.append(button);
      });
      const stamp = model.year * 12 + model.month;
      const first = model.days[0];
      const last = model.days[model.days.length - 1];
      previous.disabled = !first || stamp <= Number(first.slice(0, 4)) * 12 + Number(first.slice(5, 7)) - 1;
      next.disabled = !last || stamp >= Number(last.slice(0, 4)) * 12 + Number(last.slice(5, 7)) - 1;
      selected.textContent = model.draft ? `Sélection : ${format(model.draft)}` : 'Choisissez un jour en gras, puis validez avec OK.';
      apply.disabled = !model.commit();
    }
    function open() {
      if (dialog.open || trigger.disabled) return;
      model = createCalendarModel(getDays(), getAnchor());
      if (!model.days.length) return;
      year.replaceChildren();
      const first = Number(model.days[0].slice(0, 4));
      const last = Number(model.days[model.days.length - 1].slice(0, 4));
      for (let value = first; value <= last; value += 1) year.append(new Option(String(value), String(value)));
      render();
      dialog.showModal();
      trigger.setAttribute('aria-expanded', 'true');
      grid.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
    }
    function close() {
      if (dialog.open) dialog.close();
      model = null;
      trigger.setAttribute('aria-expanded', 'false');
      trigger.focus({ preventScroll: true });
    }
    grid.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-day]');
      if (!button || !model || !model.choose(button.dataset.day)) return;
      const day = model.draft;
      render();
      grid.querySelector(`[data-day="${day}"]`)?.focus({ preventScroll: true });
    });
    month.addEventListener('change', () => { model?.setMonth(Number(year.value), Number(month.value)); render(); });
    year.addEventListener('change', () => { model?.setMonth(Number(year.value), Number(month.value)); render(); });
    previous.addEventListener('click', () => { if (model) model.setMonth(model.year, model.month - 1); render(); });
    next.addEventListener('click', () => { if (model) model.setMonth(model.year, model.month + 1); render(); });
    apply.addEventListener('click', () => {
      const day = model?.commit();
      if (!day || !getDays().includes(day)) return;
      close();
      onApply(day);
    });
    dialog.querySelector('#capture-calendar-cancel').addEventListener('click', close);
    dialog.addEventListener('cancel', (event) => { event.preventDefault(); close(); });
    trigger.addEventListener('click', open);
    return { close, destroy() { close(); trigger.removeEventListener('click', open); dialog.remove(); } };
  }

  const api = { calendarMonthCells, createCalendarModel, mountCaptureCalendar };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LumenCalendar = api;
})(typeof window !== 'undefined' ? window : globalThis);
