import { defineTool } from '@deepseek-ai/dsh-tools';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';

const formalModule = new URL('./formal-automatic.mjs', import.meta.url);
formalModule.searchParams.set('revision', createHash('sha256').update(await readFile(formalModule)).digest('hex'));
const { dedicatedWorkspace, runFormal } = await import(formalModule.href);

export const name = 'worldanalysis-native-formal';
export const inject = ['tools'];
const RUNNER_VERSION = '1.0.6';

export async function apply(ctx) {
  const root = dedicatedWorkspace(ctx.get('profileContext'));
  if (root === null) return;
  ctx.tools.register(defineTool({
    name: 'dsh_worldanalysis_run_formal',
    description: 'Worldanalysis formal runner 1.0.6. Execute one accepted mother-folder transfer in its bound browser. A corrective run requires pinned admission. An unknown outcome requires read-only reconciliation.',
    parameters: { taskId: { type: 'string', required: true } },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          state: { type: 'string', required: true },
          runner_version: { type: 'string', enum: [RUNNER_VERSION], required: true },
          reason: { type: 'string' },
          cloud_submissions: { oneOf: [{ type: 'integer' }, { type: 'null' }], required: true },
          receipt: { type: 'string' },
          plan_published: { type: 'boolean' },
        },
      },
      render: (_args, result) => [{ type: 'text', text: JSON.stringify(result) }],
    },
    timeoutMs: 300000,
    isConcurrencySafe: () => false,
    async execute(args, exec) {
      const result = await runFormal({ root, args, exec, executor: ctx.get('tools') });
      return { ...result, runner_version: RUNNER_VERSION };
    },
  }));
}
