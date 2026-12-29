import { z } from 'zod';

export const breadcrumbSchema = z.object({
  label: z.string(),
  href: z.string().nullable().default(null),
});

export const resourceTabSchema = z.object({
  label: z.string(),
  href: z.string(),
  current: z.boolean().default(false),
});

export const bootstrapSchema = z.object({
  screen: z.enum(['setup', 'login', 'account', 'dashboard', 'projects', 'project', 'environment', 'service', 'catalog', 'install', 'manage', 'newProject', 'newEnvironment', 'deployment', 'cluster', 'operations', 'monitoring', 'scaling', 'jobs', 'servers', 'stacks', 'networks', 'serviceNetworks',
    'workload', 'terminal', 'files', 'backups', 'integrations', 'newRegistry', 'editRegistry', 'newBackupStorage', 'editBackupStorage', 'onboarding', 'serverDetail', 'oauthSetup', 'history', 'logs', 'containers', 'health', 'variables', 'volumes', 'panel']),
  id: z.number().nullable(),
  panelPath: z.string().nullable().default(null),
  provider: z.string().nullable().default(null),
  jobId: z.number().nullable().default(null),
  csrf: z.string().min(1),
  username: z.string(),
  staff: z.boolean(),
  superuser: z.boolean(),
  owner: z.boolean().default(false),
  integrationPermissions: z.array(z.string()).default([]),
  canMonitor: z.boolean().optional(),
  networkPermissions: z.array(z.string()).optional(),
  stackPermissions: z.array(z.string()).optional(),
  version: z.string(),
  messages: z.array(z.object({ text: z.string(), level: z.string() })).default([]),
  breadcrumbs: z.array(breadcrumbSchema).default([]),
  tabs: z.array(resourceTabSchema).default([]),
  route_tls: z.boolean().default(false),
  login: z.string(),
  logout: z.string(),
  next: z.string().default(''),
  setup: z.object({
    tokenRequired: z.boolean(), username: z.string(), email: z.string(),
    errors: z.record(z.string(), z.array(z.string())),
  }).optional(),
  loginError: z.boolean().default(false),
  directoryLogin: z.boolean().optional(),
  identityProviders: z.object({ label: z.string(), url: z.string() }).array().optional(),
  identityDenied: z.boolean().optional(),
});

export type Bootstrap = z.infer<typeof bootstrapSchema>;
export type Breadcrumb = z.infer<typeof breadcrumbSchema>;
export type ResourceTabData = z.infer<typeof resourceTabSchema>;

export const deploymentSchema = z.object({
  id: z.number(),
  state: z.string(),
  state_label: z.string(),
});

export const serviceSchema = z.object({
  id: z.number(),
  slug: z.string(),
  project: z.string(),
  environment: z.string(),
  image: z.string(),
  repository: z.string(),
  port: z.number(),
  domains: z.array(z.string()),
  tags: z.array(z.string()),
  latest_deployment: deploymentSchema.nullable(),
});

export const operationSchema = z.enum(['deploy', 'stop', 'restart', 'no_cache']);
export type Operation = z.infer<typeof operationSchema>;
