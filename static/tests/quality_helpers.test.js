const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const appPath = process.env.LUMEN_QUALITY_APP || '../app.js';
const app = require(path.resolve(__dirname, appPath));
const stagedIndex = fs.readFileSync(
  path.join(path.dirname(path.resolve(__dirname, appPath)), 'index.html'),
  'utf8',
);

const {
  buildPhotoQuery,
  normaliseSimilarity,
  normaliseQualitySensitivity,
  similarityGroupValue,
  qualityGroupValue,
  qualityLabelForGroup,
  similarityGroupTitle,
  qualityEmptyState,
  analysisManagerForMode,
  analysisEndpointsForMode,
} = app;

test('buildPhotoQuery composes the quality overview with valid filters and sensitivity', () => {
  const query = new URLSearchParams(buildPhotoQuery({
    similarity: 'quality',
    qualitySensitivity: 'high',
    similarityView: 'stacks',
    mediaType: 'photo',
    importedOnly: true,
    rating: '0',
    directory: 'opaque/token+=',
    sort: 'directory_desc',
    offset: 24,
    limit: 24,
  }));

  assert.equal(query.get('similarity'), 'quality');
  assert.equal(query.get('quality_sensitivity'), 'high');
  assert.equal(query.get('similarity_view'), 'stacks');
  assert.equal(query.get('media_type'), 'photo');
  assert.equal(query.get('imported_only'), 'true');
  assert.equal(query.get('rating'), '0');
  assert.equal(query.get('directory'), 'opaque/token+=');
  assert.equal(query.get('sort'), 'directory_desc');
  assert.equal(query.get('offset'), '24');
  assert.equal(query.get('limit'), '24');
});

test('quality sensitivity defaults safely and never leaks into near or content queries', () => {
  assert.equal(normaliseSimilarity('quality'), 'quality');
  assert.equal(normaliseQualitySensitivity('low'), 'low');
  assert.equal(normaliseQualitySensitivity(' medium '), 'medium');
  assert.equal(normaliseQualitySensitivity('invalid'), 'medium');
  assert.equal(normaliseQualitySensitivity(''), 'medium');

  const near = new URLSearchParams(buildPhotoQuery({
    similarity: 'near',
    qualitySensitivity: 'high',
    similarityGroup: 'near:17',
    similarityView: 'stacks',
  }));
  assert.equal(near.get('similarity_group'), 'near:17');
  assert.equal(near.has('quality_sensitivity'), false);
  assert.equal(near.has('similarity_view'), false);

  const content = new URLSearchParams(buildPhotoQuery({
    similarity: 'content',
    qualitySensitivity: 'low',
    similarityGroup: 'quality:blur',
  }));
  assert.equal(content.get('similarity'), 'content');
  assert.equal(content.has('similarity_group'), false);
  assert.equal(content.has('quality_sensitivity'), false);
  assert.equal(content.has('similarity_view'), false);

  const invalidQualityGroup = new URLSearchParams(buildPhotoQuery({
    similarity: 'quality',
    qualitySensitivity: 'invalid',
    similarityGroup: 'quality:17',
    similarityView: 'stacks',
  }));
  assert.equal(invalidQualityGroup.get('quality_sensitivity'), 'medium');
  assert.equal(invalidQualityGroup.has('similarity_group'), false);
  assert.equal(invalidQualityGroup.get('similarity_view'), 'stacks');
});

test('quality piles accept singleton non-numeric tokens while preserving near/content grouping rules', () => {
  const blur = { media_type: 'photo', similarity_group: 'quality:blur', similarity_size: 1 };
  const exposure = { media_type: 'photo', similarity_group: 'quality:exposure', similarity_size: 3 };
  const numericQuality = { media_type: 'photo', similarity_group: 'quality:1', similarity_size: 3 };
  const nearSingleton = { media_type: 'photo', similarity_group: 'near:solo', similarity_size: 1 };
  const video = { media_type: 'video', similarity_group: 'quality:blur', similarity_size: 2 };

  assert.equal(similarityGroupValue(blur, 'quality'), 'quality:blur');
  assert.equal(qualityGroupValue(exposure), 'quality:exposure');
  assert.equal(similarityGroupValue(numericQuality, 'quality'), null);
  assert.equal(similarityGroupValue(nearSingleton, 'near'), null);
  assert.equal(similarityGroupValue(video, 'quality'), null);
  assert.equal(qualityLabelForGroup('quality:blur'), 'Flou probable');
  assert.equal(qualityLabelForGroup('quality:exposure'), 'Exposition à vérifier');
  assert.equal(
    similarityGroupTitle(blur, 'quality'),
    'Flou probable · 1 image',
  );
  assert.equal(
    similarityGroupTitle(exposure, 'quality'),
    'Exposition à vérifier · 3 images',
  );
});

test('quality empty states distinguish no analysis, running, zero candidates, no media, and errors', () => {
  assert.equal(qualityEmptyState({}), 'not-analyzed');
  assert.equal(qualityEmptyState({ total: 8, updated_at: null }), 'not-analyzed');
  assert.equal(qualityEmptyState({ total: 8, updated_at: null }, 0), 'no-media');
  assert.equal(qualityEmptyState({ running: true, total: 8 }), 'running');
  assert.equal(
    qualityEmptyState({ total: 8, analyzed: 8, updated_at: '2026-11-22T10:00:00Z', errors: [] }),
    'zero-candidates',
  );
  assert.equal(
    qualityEmptyState({ total: 0, analyzed: 0, updated_at: '2026-11-22T10:00:00Z', errors: [] }),
    'no-media',
  );
  assert.equal(
    qualityEmptyState({ total: 8, analyzed: 8, updated_at: '2026-11-22T10:00:00Z', errors: ['unreadable'] }),
    'errors',
  );
});

test('quality analysis has an independent manager and endpoint family', () => {
  assert.equal(analysisManagerForMode('quality'), 'quality');
  assert.equal(analysisManagerForMode('near'), 'similarity');
  assert.equal(analysisManagerForMode('content'), 'similarity');
  assert.equal(analysisManagerForMode(''), 'similarity');
  assert.deepEqual(analysisEndpointsForMode('quality'), {
    status: '/api/quality/status',
    analyze: '/api/quality/analyze',
    cancel: '/api/quality/cancel',
  });
  assert.deepEqual(analysisEndpointsForMode('near'), {
    status: '/api/similarity/status',
    analyze: '/api/similarity/analyze',
    cancel: '/api/similarity/cancel',
  });
});

test('staged quality controls expose French sensitivity, warning, and a unique asset version', () => {
  assert.match(stagedIndex, /id="quality-sensitivity"/);
  assert.match(stagedIndex, /<option value="low">Faible<\/option>/);
  assert.match(stagedIndex, /<option value="medium"[^>]*>Normale<\/option>/);
  assert.match(stagedIndex, /<option value="high">Élevée<\/option>/);
  assert.match(stagedIndex, /id="quality-notice"/);
  assert.match(
    stagedIndex,
    /Suggestions : le flou artistique et les expositions volontaires peuvent être signalés\./,
  );
  assert.match(stagedIndex, /\/static\/style\.css\?v=20261122-quality-review1/);
  assert.match(stagedIndex, /\/static\/app\.js\?v=20261122-quality-review1/);
});
