const {test} = require('node:test');
const assert = require('node:assert/strict');
const {resourceImagePath} = require('../_tools/course_production/verify_obsidian.cjs');

test('actual resource identity keeps nested paths, Unicode, literal percent and plus', () => {
  const base = 'G:\\Worldanalysis\\.runtime\\ob\\reader\\搬移后的学习库';
  const full = 'G:/Worldanalysis/.runtime/ob/reader/搬移后的学习库/课/课件/原图/课堂配图/图+%20.png';
  const uri = 'app://local/' + encodeURI(full).replaceAll('%2520', '%2520') + '?cache=123';
  assert.equal(resourceImagePath(uri, base, '课'), '课件/原图/课堂配图/图+%20.png');
  assert.equal(resourceImagePath('file:///' + encodeURI(full), base, '课'), '课件/原图/课堂配图/图+%20.png');
});

test('same basename from another vault, course or remote image cannot prove the expected path', () => {
  const base = 'G:/short/vault';
  assert.equal(resourceImagePath('app://local/G:/short/vault/课/课件/原图/a.png', base, '课'), '课件/原图/a.png');
  for (const uri of ['app://local/G:/other/vault/课/课件/原图/a.png',
    'app://local/G:/short/vault/另一课/课件/原图/a.png',
    'https://example.test/G:/short/vault/课/课件/原图/a.png', 'app://local/%broken']) {
    assert.equal(resourceImagePath(uri, base, '课'), null);
  }
});
