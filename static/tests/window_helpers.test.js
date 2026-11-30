const test = require('node:test');
const assert = require('node:assert/strict');

const appPath = process.env.LUMEN_WINDOW_APP || '../app.js';
const {
  galleryWindowBounds,
  isValidCaptureDay,
  buildPhotoDaysQuery,
  findPreviousDay,
  findNextDay,
  resetCaptureDayFilter,
} = require(appPath);

test('galleryWindowBounds keeps the current page with one adjacent page on each side', () => {
  assert.deepEqual(
    galleryWindowBounds({ entryCount: 240, pageIndex: 0, pageSize: 24 }),
    { start: 0, end: 48 }
  );
  assert.deepEqual(
    galleryWindowBounds({ entryCount: 240, pageIndex: 1, pageSize: 24 }),
    { start: 0, end: 72 },
  );
  assert.deepEqual(
    galleryWindowBounds({ entryCount: 240, pageIndex: 9, pageSize: 24 }),
    { start: 192, end: 240 },
  );
});

test('galleryWindowBounds expands around all visible pages without dropping the viewport', () => {
  assert.deepEqual(
    galleryWindowBounds({
      entryCount: 240,
      pageSize: 24,
      visibleIndices: [10, 90],
    }),
    { start: 0, end: 120 },
  );
});

test('isValidCaptureDay accepts exact calendar dates only', () => {
  assert.equal(isValidCaptureDay('2026-02-28'), true);
  assert.equal(isValidCaptureDay('2024-02-29'), true);
  assert.equal(isValidCaptureDay('2026-02-29'), false);
  assert.equal(isValidCaptureDay('2026-2-28'), false);
  assert.equal(isValidCaptureDay('2026-13-01'), false);
  assert.equal(isValidCaptureDay('not-a-day'), false);
});

test('buildPhotoDaysQuery keeps filters and group mode but strips day and pagination state', () => {
  const query = new URLSearchParams(buildPhotoDaysQuery({
    captureDay: '2026-01-08',
    mediaType: 'photo',
    importedOnly: true,
    rating: '0',
    dateFrom: '2026-01-01',
    dateTo: '2026-01-31',
    similarity: 'content',
    similarityGroup: 'content:17',
    similarityView: 'stacks',
    qualitySensitivity: 'high',
    sort: 'date_desc',
    offset: 48,
    limit: 24,
  }));

  assert.equal(query.get('media_type'), 'photo');
  assert.equal(query.get('imported_only'), 'true');
  assert.equal(query.get('rating'), '0');
  assert.equal(query.get('date_from'), '2026-01-01');
  assert.equal(query.get('date_to'), '2026-01-31');
  assert.equal(query.get('similarity'), 'content');
  assert.equal(query.get('similarity_group'), 'content:17');
  assert.equal(query.get('sort'), 'date_desc');
  assert.equal(query.has('capture_day'), false);
  assert.equal(query.has('offset'), false);
  assert.equal(query.has('limit'), false);
  assert.equal(query.has('similarity_view'), false);
});

test('day navigation finds chronological neighbors regardless of response order', () => {
  const days = ['2026-02-01', '2026-01-02', '2026-01-18'];
  assert.equal(findPreviousDay(days, '2026-01-18'), '2026-01-02');
  assert.equal(findNextDay(days, '2026-01-18'), '2026-02-01');
  assert.equal(findPreviousDay(days, '2026-01-01'), null);
  assert.equal(findNextDay(days, '2026-02-01'), null);
});

test('resetCaptureDayFilter clears only the exact-day filter', () => {
  const filters = {
    captureDay: '2026-01-18',
    dateFrom: '2026-01-01',
    dateTo: '2026-01-31',
    sort: 'date_desc',
    rating: '0',
  };
  assert.deepEqual(resetCaptureDayFilter(filters), {
    captureDay: '',
    dateFrom: '2026-01-01',
    dateTo: '2026-01-31',
    sort: 'date_desc',
    rating: '0',
  });
  assert.equal(filters.captureDay, '2026-01-18');
});
