import { z } from 'zod';

export const columns = { base: 1, sm: 2, lg: 3 };
const people = z.array(z.object({ id: z.number(), username: z.string() })).optional();
export const saved = z.object({ id: z.number(), version: z.number() });
export const library = z.object({
  stacks: z.array(saved.extend({
    name: z.string(), description: z.string(), kind: z.string(), count: z.number(),
    creator: z.string(), updated: z.string(),
  })),
});
const parameter = z.object({
  key: z.string(), name: z.string().trim().min(1), description: z.string(), section: z.string(),
  type: z.string(), configurable: z.boolean(), required: z.boolean(), default: z.string(),
  options: z.array(z.string()), retain: z.boolean().optional(),
});
export type Parameter = z.infer<typeof parameter>;
const mount = z.object({ type: z.string().optional(), name: z.string().optional(), source: z.string().optional(),
  target: z.string(), read_only: z.boolean().optional() });
const route = z.object({ target_port: z.number().nullable(), path_prefix: z.string() });
const definition = z.object({
  kind: z.string(), fields: z.array(parameter), sections: z.array(z.string()), volumes: z.array(mount),
  routes: z.array(route), image: z.string(), dependency_required: z.boolean(),
});
export type Definition = z.infer<typeof definition>;
const connections = z.array(z.object({ id: z.number(), kind: z.string(), name: z.string(), host: z.string(), oauth_provider: z.string() }));
export const draft = z.object({ name: z.string(), definition, people, connections: connections.default([]) });
export const details = saved.extend({
  name: z.string(), description: z.string(), people, members: z.array(z.number()).optional(), connections: connections.default([]),
  versions: z.array(z.object({ number: z.number(), notes: z.string(), created: z.string(), author: z.string(), definition })).min(1),
});
export type Details = z.infer<typeof details>;
export const options = z.object({
  environments: z.array(z.object({ id: z.number(), name: z.string(), project: z.string(), project_id: z.number() })),
  connections,
  nodes: z.array(z.object({ id: z.string(), name: z.string() })),
  dependencies: z.array(z.object({ id: z.number(), slug: z.string(), scope_id: z.number(), database_engine: z.string() })),
  databases: z.array(z.string()), database: z.boolean(), canDeploy: z.boolean(),
});
export type Options = z.infer<typeof options>;
export const rowSchema = z.object({
  environment: z.number().positive(), slug: z.string().max(40).regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/),
  values: z.record(z.string(), z.string()), domains: z.array(route.extend({ hostname: z.string().trim().min(1) })),
  confirm_binds: z.boolean(), node: z.string(), database: z.string(), username: z.string(),
  dependency: z.number().nullable(), password: z.string(),
});
export type Row = z.infer<typeof rowSchema> & { id: number; project: number };
export const plan = z.object({
  run: z.number(), deploy: z.boolean(), expires: z.string(),
  preview: z.array(z.object({
    slug: z.string(), project: z.string(), environment: z.string(), revision: z.string(), image: z.string(),
    warnings: z.array(z.string()), mounts: z.array(mount), domains: z.array(route.extend({ hostname: z.string() })),
    node: z.string(), dependency: z.number().nullable(), database: z.string(), username: z.string(),
    parameters: z.array(z.object({ name: z.string(), key: z.string(), value: z.string(), overridden: z.boolean() })),
    connections: z.array(z.object({ name: z.string(), host: z.string(), id: z.number() })),
  })),
});
export type Plan = z.infer<typeof plan>;
export const instances = z.object({
  instances: z.array(z.object({ id: z.number(), service: z.number(), slug: z.string(), project: z.string(), environment: z.string(),
    version: z.number(), state: z.string(), job: z.number().nullable(), run: z.number().nullable() })),
});
export const run = instances.extend({ run: z.number(), stack: z.number(), version: z.number(), state: z.string() });
export const label = (kind: string) => ({ git: 'Git repository', registry: 'Docker image' }[kind] ?? kind);
export const problemText = (e: unknown) => e instanceof Error ? e.message : 'Request failed. Try again.';
