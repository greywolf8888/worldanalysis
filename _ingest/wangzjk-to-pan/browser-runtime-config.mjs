import { lstat, readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

export function validCloudTarget(value) {
  return typeof value === 'string' && value.length <= 768 && value.startsWith('/apps/')
    && value.slice(1).split('/').every(part => part && part !== '.' && part !== '..'
      && part.trim() === part && !part.endsWith('.') && !/[\\:%\x00-\x1f]/.test(part));
}

export async function readLegacyBrowserSettings(location = new URL('./state/fast-ui-local.json', import.meta.url)) {
  const file = fileURLToPath(location);
  let info;
  try { info = await lstat(file); }
  catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  const parent = await lstat(fileURLToPath(new URL('.', location)));
  if (!parent.isDirectory() || parent.isSymbolicLink() || !info.isFile() || info.isSymbolicLink() || info.size > 4096) {
    throw Error('INVALID_LOCAL_BROWSER_SETTINGS');
  }
  const settings = JSON.parse(await readFile(file, 'utf8'));
  const label = settings?.legacyAccountLabel;
  if (!settings || Object.keys(settings).sort().join(',') !== 'legacyAccountLabel,targetRoot'
      || !validCloudTarget(settings.targetRoot) || typeof label !== 'string'
      || label.length < 4 || label.length > 128 || label.trim() !== label || /[\x00-\x1f\x7f]/.test(label)) {
    throw Error('INVALID_LOCAL_BROWSER_SETTINGS');
  }
  return Object.freeze(settings);
}

export function configuredQuickUi(source, targetRoot, legacyAccountLabel = null) {
  if (targetRoot !== '/Worldanalysis' && !validCloudTarget(targetRoot)) throw Error('PINNED_CLOUD_TARGET_REQUIRED');
  const settings = JSON.stringify({ targetRoot, legacyAccountLabel });
  return `(()=>{const worldanalysisQuickUiSettings=${settings};return (${source.trim().replace(/;$/, '')});})()`;
}
