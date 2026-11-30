import { defineTool } from '@deepseek-ai/dsh-tools';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';

const formalModule = new URL('./formal.mjs', import.meta.url);
formalModule.searchParams.set('revision', createHash('sha256').update(await readFile(formalModule)).digest('hex'));
const { dedicatedWorkspace, runFormal } = await import(formalModule.href);

export const name = 'worldanalysis-native-formal';
export const inject = ['tools'];

export async function apply(ctx) {
  const root = dedicatedWorkspace(ctx.get('profileContext'));
  if (root === null) return;
  ctx.tools.register(defineTool({
    name: 'dsh_worldanalysis_run_formal',
    description: 'Continue one previously accepted Worldanalysis mother-folder transfer in its original dedicated browser after its no-action preflight. A corrective run requires its own pinned admission. An unknown result requires read-only reconciliation.',
    parameters: { taskId: { type: 'string', required: true } },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          state: { type: 'string', required: true },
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
      return runFormal({ root, args, exec, executor: ctx.get('tools') });
    },
  }));
}
