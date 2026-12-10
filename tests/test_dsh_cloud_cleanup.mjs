import assert from 'node:assert/strict';
import test from 'node:test';
import { cloudCleanupPrompt } from '../_tools/dsh-cloud-cleanup.mjs';

test('read-only review does not inherit the separate recycle authority', () => {
  const prompt = cloudCleanupPrompt({ kind: 'dedicated_cloud_cleanup_review', relative: 'fixture.json', sha256: 'a'.repeat(64) }, 'fixture', 'fixture-session').join('\n');
  assert.match(prompt, /严格零云写入/);
  assert.match(prompt, /不转存、下载、改名、创建或删除/);
  assert.match(prompt, /no_unpreserved_changes_proven/);
  assert.match(prompt, /无法证明的完整性必须false或未知/);
});

test('recycle instructions keep exact mother identity, one effect and two readbacks', () => {
  const prompt = cloudCleanupPrompt({ kind: 'dedicated_cloud_cleanup_recycle', relative: 'fixture.json', sha256: 'a'.repeat(64) }, 'fixture', 'fixture-session').join('\n');
  assert.match(prompt, /正常移入回收站一次/);
  assert.match(prompt, /原父层同ID已不在/);
  assert.match(prompt, /回收站同一ID确实存在/);
  assert.match(prompt, /禁止永久删除、清空回收站/);
  assert.match(prompt, /不换身份或执行端重试/);
});
