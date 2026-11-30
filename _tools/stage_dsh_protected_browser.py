"""Build a separate pinned Browser plugin candidate without modifying the running profile."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfile, copytree
import sys


PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = PROJECT / '.runtime'
SOURCE = RUNTIME / 'dsh-worldanalysis/home/profiles/desktop/node_modules/dsh-builtin-browser'
TOOL = Path('lib/tool-browser/index.js')
PROVIDER = Path('lib/browser-electron/provider.js')
EXPECTED = {
    TOOL: '6e54a4233121b0a1604d5e87aded13709ecfcf28d40e736b26dec30717c847ae',
    PROVIDER: '9a990d004c4088088ab4e3a880e53a4113dc9c46c2716996e35b07e91b1cec5a',
}


PROTECTED_METHOD = '''    async worldanalysisSubmitOrdinaryShare(session, tabId, pageAddress, code, signal) {
        this.assertActionAllowed('execute');
        const owned = this.session(session);
        const tab = this.activeTab(owned);
        if (tab.id !== tabId) return false;
        signal?.throwIfAborted();
        const challenge = await this.detectChallenge(session, signal);
        if (challenge.blocked !== false || this.activeTab(owned) !== tab) return false;
        signal?.throwIfAborted();
        const script = '(' + submitOrdinaryShare.toString() + ')(' +
            [pageAddress, code, APPROVED_BACKGROUND_PATH_SHA256].map(value => JSON.stringify(value)).join(',') + ')';
        // Keep private input out of public tool events and provider replay history.
        const result = await withTimeout(handleSendEvaluate(tab.handle, script), 10000, signal,
            'Protected share outcome unavailable');
        if (!result.ok) throw new Error('Protected share outcome unavailable');
        this.record(owned, 'fill', {fields: 1, submit: true}, result.value === true);
        return result.value === true;
    }
'''


def replace_one(text, needle, replacement):
    if text.count(needle) != 1:
        raise ValueError('固定的浏览器代码锚点不同')
    return text.replace(needle, replacement)


def stage(destination, python, background_path_sha256, source):
    runtime = RUNTIME.resolve(strict=True)
    if destination.exists() or destination.is_symlink() or destination.parent.resolve(strict=True) != destination.parent or not destination.is_relative_to(runtime):
        raise ValueError('候选包须写入项目运行目录下一个全新目录')
    source = source.resolve(strict=True)
    if not source.is_relative_to(runtime):
        raise ValueError('内置浏览器基线须来自项目运行目录')
    manifest = json.loads((source / 'package.json').read_bytes())
    if (manifest.get('name'), manifest.get('version')) != ('dsh-builtin-browser', '0.5.7'):
        raise ValueError('当前内置浏览器版本与补丁不同')
    verified = {}
    for relative, digest in EXPECTED.items():
        raw = (source / relative).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError('内置浏览器的固定源文件指纹不同')
        verified[relative] = raw.decode()
    tool = replace_one(verified[TOOL], "import { defineTool } from '@deepseek-ai/dsh-tools';",
        "import { defineTool } from '@deepseek-ai/dsh-tools';\nimport { protectedShareTool, protectedShareOpenTool } from './worldanalysis-protected-share.mjs';")
    anchor = "    registerSafely(defineTool({\n        name: 'dsh_browser_open',"
    registration = ("    const protectedShareOptions = {browser: () => ctx.get('browser'), state, taskKey, assertAllowed, "
        f"ensureSession, agentOf, workspace: {json.dumps(str(PROJECT))}, python: {json.dumps(str(python))}" + "};\n"
        "    registerSafely(defineTool(protectedShareOpenTool(protectedShareOptions)));\n"
        "    registerSafely(defineTool(protectedShareTool(protectedShareOptions)));\n")
    tool = replace_one(tool, anchor, registration + anchor)
    provider = replace_one(verified[PROVIDER], 'export class ElectronBrowserProvider {',
        "import { submitOrdinaryShare, registerProtectedBrowserSession, forgetProtectedBrowserSession, isProtectedShareAddress } from '../tool-browser/worldanalysis-protected-share.mjs';\n\nexport class ElectronBrowserProvider {")
    provider = replace_one(provider, '        return Promise.resolve(id);',
        '        registerProtectedBrowserSession(id, this);\n        return Promise.resolve(id);')
    provider = replace_one(provider, '            this.sessions.delete(session);',
        '            forgetProtectedBrowserSession(session);\n            this.sessions.delete(session);')
    method = replace_one(PROTECTED_METHOD, 'APPROVED_BACKGROUND_PATH_SHA256', json.dumps(background_path_sha256))
    provider = replace_one(provider, '    async fillForm(session, request, signal) {',
        method + '    async fillForm(session, request, signal) {')
    provider = replace_one(provider, '    record(s, action, params, ok, detail) {',
        '    record(s, action, params, ok, detail) {\n        if (isProtectedShareAddress(params?.url)) return;')
    provider = replace_one(provider, "            if (url === '' || url.startsWith('about:') || url.startsWith('devtools:'))",
        "            if (url === '' || url.startsWith('about:') || url.startsWith('devtools:') || isProtectedShareAddress(url))")
    copytree(source, destination, ignore=lambda _directory, names: set(names).intersection({'node_modules', '.git'}))
    (destination / TOOL).write_text(tool, encoding='utf-8', newline='\n')
    (destination / PROVIDER).write_text(provider, encoding='utf-8', newline='\n')
    copyfile(PROJECT / '_tools/dsh_protected_share_code.mjs', destination / TOOL.parent / 'worldanalysis-protected-share.mjs')
    print(json.dumps({'candidate': destination.relative_to(PROJECT).as_posix(), 'base_version': manifest['version'],
                      'source_verified': True, 'live_install_changed': False}, ensure_ascii=False))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--background-path-sha256', help='专用 DSH 已核实的同源背景帧路径指纹')
    parser.add_argument('--base-directory', type=Path, default=SOURCE, help='项目内未改动的内置浏览器基线目录')
    args = parser.parse_args()
    destination = args.destination.absolute()
    python = Path(sys.executable).resolve(strict=True)
    if python.name.lower() != 'python.exe':
        raise ValueError('请使用项目现有 Windows Python 运行候选包准备命令')
    if args.background_path_sha256 is not None and not re.fullmatch(r'[a-f0-9]{64}', args.background_path_sha256):
        parser.error('背景帧路径指纹必须是 64 位小写十六进制')
    stage(destination, python, args.background_path_sha256, args.base_directory)


if __name__ == '__main__':
    main()
