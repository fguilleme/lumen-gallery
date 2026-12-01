const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const modulePath = path.join(__dirname, '../gallery-calendar.js');

test('calendar draft is independent and OK commits precisely the chosen available date', () => {
  const { createCalendarModel } = require(modulePath);
  assert.equal(typeof createCalendarModel, 'function', 'Date selection needs a separate draft until OK');
  const days=['2026-01-03','2026-01-28','2026-02-02'];
  const model=createCalendarModel(days,'2026-01-03');
  assert.equal(model.draft,'2026-01-03');
  assert.equal(model.choose('2026-01-28'),true);
  assert.equal(model.draft,'2026-01-28');
  assert.equal(model.commit(),'2026-01-28');
  assert.equal(model.choose('2026-01-29'),false);
  assert.equal(model.commit(),'2026-01-28');
  assert.deepEqual(days,['2026-01-03','2026-01-28','2026-02-02']);
  model.setMonth(2026,1);
  assert.equal(model.commit(),null,'Changing month requires selecting a day in that month');
  assert.equal(model.choose('2026-02-02'),true);
  assert.equal(model.commit(),'2026-02-02');
});

test('calendar identifies only real photo days within a Monday-first month', () => {
  assert.ok(fs.existsSync(modulePath), 'A calendar with per-day availability is required');
  const { calendarMonthCells } = require(modulePath);
  const cells = calendarMonthCells(2024, 1, ['2024-02-01','2024-02-29','2024-03-01']);
  assert.equal(cells.length,42);
  assert.equal(cells.filter(Boolean).length,29);
  assert.equal(cells.findIndex(cell => cell && cell.number===1),3);
  assert.deepEqual(cells.filter(cell => cell?.available).map(cell => cell.day),['2024-02-01','2024-02-29']);
  assert.equal(cells.some(cell => cell?.day==='2024-03-01'),false);
});
