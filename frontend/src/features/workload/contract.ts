import { z } from 'zod';

export const phases = {
  init: 'Init container', pre_deploy: 'Pre-deploy hook', companion: 'Companion',
  post_deploy: 'Post-deploy hook', pre_stop: 'Pre-stop hook', rollback: 'Rollback hook',
};
export type Phase = keyof typeof phases;

const step = z.object({
  phase: z.enum(Object.keys(phases) as Phase[]), name: z.string().regex(/^[a-z](?:[a-z0-9-]{0,22}[a-z0-9])?$/, 'Use a lowercase name of up to 24 characters.'),
  image: z.string().max(300), command: z.string().max(4096), inherit_env: z.boolean(), shared_volume: z.string(),
  memory_mb: z.number().int().min(8).max(1048576), cpu_millicores: z.number().int().min(1).max(64000),
  replicas: z.number().int().min(1).max(20), timeout: z.number().int().min(5).max(1800),
  failure: z.enum(['abort', 'continue']),
}).refine(s => s.phase === 'companion' || !!s.command.trim(), 'Enter a command for each init container and hook.');

export type Step = z.infer<typeof step>;
export const config = z.object({
  dependencies: z.array(z.object({ service: z.number().int().positive(), condition: z.enum(['running', 'healthy']) })).max(20),
  steps: step.array().max(16), timeout: z.number().int().min(5).max(1800),
});
export type Config = z.infer<typeof config>;
export const listing = z.object({
  name: z.string(), revision: z.number(), config, pending: z.boolean(),
  choices: z.array(z.object({ id: z.number(), slug: z.string(), runtime__state: z.string().nullable() })),
  volumes: z.string().array(),
  live: z.array(z.object({ name: z.string(), address: z.string(), running: z.number(), desired: z.number() })).nullable(),
});
export type WorkloadData = z.infer<typeof listing>;

export function createStep(phase: Phase): Step {
  return {
    phase, name: '', image: '', command: '', inherit_env: false, shared_volume: '',
    memory_mb: 128, cpu_millicores: 250, replicas: 1, timeout: 120, failure: 'abort',
  };
}
