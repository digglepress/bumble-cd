import { Link } from 'react-router-dom';
import { create } from 'zustand';
import { z } from 'zod';
import {
  Activity, ArrowRight, BarChart3, BookOpen, Boxes, Box, Cable, Cloud, Database, FileText,
  GitBranch, GitFork, Globe, HardDrive, Layers, LayoutGrid, List, Search, Server, Zap,
} from 'lucide-react';

import { errorDescription, useResource } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  ErrorState, LoadingState, PageHeader, Section, WaggleActionIcon, WaggleBadge, WaggleButton,
  WaggleCard, WaggleGroup, WaggleNativeSelect, WaggleStack, WaggleText, WaggleTextInput,
} from '@/ui';
import './catalog.css';

const template = z.object({
  key: z.string(), name: z.string(), description: z.string(), image: z.string(), category: z.string(),
  docs: z.string(), website: z.string(), updated: z.string(), version: z.string(), outdated: z.boolean(),
  manager: z.string(), databases: z.array(z.string()), settings: z.array(z.string()), path: z.string(),
  port: z.number(), health: z.string(),
});
export const catalogSchema = z.object({
  stacks: z.array(z.object({ id: z.number(), name: z.string(), description: z.string(), version: z.number(), updated: z.string(), kind: z.string() })).default([]),
  name: z.string(), project: z.string(), templates: z.array(template).default([]),
  dependencies: z.array(z.object({ id: z.number(), name: z.string(), engine: z.string() })).default([]),
  nodes: z.array(z.object({ id: z.string(), name: z.string() })).default([]),
});
const categories = ['Applications', 'Databases', 'Object Storage', 'Services', 'Stacks'];
const icons: Record<string, typeof Database> = {
  git: GitBranch, registry: Box, redis: Layers, valkey: Boxes, keydb: Server, dragonfly: Zap,
  clickhouse: BarChart3, garage: HardDrive, silo: Cloud, 'uptime-kuma': Activity, n8n: Cable,
  grafana: BarChart3, gitea: GitFork, wordpress: FileText,
};
const sources = [
  { key: 'git', name: 'Git repository', description: 'Build from a connected repository and branch.' },
  { key: 'registry', name: 'Docker image', description: 'Pull an image from a public or private registry.' },
].map(source => ({ ...source, category: 'Applications', version: '', updated: '', outdated: false,
  docs: source.key === 'git' ? 'https://git-scm.com/doc' : 'https://docs.docker.com/',
  website: source.key === 'git' ? 'https://git-scm.com/' : 'https://hub.docker.com/' }));
const useCatalog = create(() => ({ grid: false, search: '', category: 'All categories' }));

export function Catalog({ bootstrap }: { bootstrap: Bootstrap }) {
  const base = '/apps/environments/' + bootstrap.id + '/new/';
  const { data, error, loading, reload } = useResource('environments/' + bootstrap.id + '/catalog/', catalogSchema);
  const { grid, search, category } = useCatalog();
  const stacks = data?.stacks.map(s => ({ ...s, key: String(s.id), category: 'Stacks', description: s.description || s.kind,
    updated: s.updated.slice(0, 10), version: 'v' + s.version, outdated: false, docs: '', website: '' })) ?? [];
  const matches = [...sources, ...(data?.templates ?? []), ...stacks].filter(item =>
    (category === 'All categories' || category === item.category)
    && [item.name, item.key, item.description, item.category, item.version].join(' ').toLowerCase().includes(search.toLowerCase().trim()));
  return (
    <WaggleStack gap="xl">
      <PageHeader eyebrow={data ? data.project + ' / ' + data.name : 'Environment'} title="Add a resource" />
      {error && <ErrorState title="Resource catalog unavailable" description={errorDescription(error)} onRetry={reload} />}
      {loading && <LoadingState label="Loading resource choices" rows={2} />}
      {data && <>
        <WaggleGroup>
          <WaggleTextInput flex={1} miw={185} aria-label="Search templates" placeholder="Search templates"
            leftSection={<Search size={16} />} value={search} onChange={e => useCatalog.setState({ search: e.currentTarget.value })} />
          <WaggleNativeSelect aria-label="Category" value={category} data={['All categories', ...categories]}
            onChange={e => useCatalog.setState({ category: e.currentTarget.value })} />
          <WaggleGroup gap={4}>
            {[List, LayoutGrid].map((Icon, i) => <WaggleActionIcon key={i} size="lg" aria-label={i ? 'Grid view' : 'List view'}
              aria-pressed={grid === !!i} variant={grid === !!i ? 'light' : 'default'} onClick={() => useCatalog.setState({ grid: !!i })}>
              <Icon size={16} />
            </WaggleActionIcon>)}
          </WaggleGroup>
        </WaggleGroup>
        {!matches.length && <WaggleText>No resources match this search.</WaggleText>}
        {categories.map(group => {
          const items = matches.filter(item => item.category === group);
          return items.length > 0 && <Section key={group} title={group}>
            <div className={grid ? 'wg-template-grid' : 'wg-template-list'}>
              {items.map(item => {
                const Icon = group === 'Stacks' ? Layers : icons[item.key] ?? Database;
                const path = group === 'Applications' ? item.key : 'templates/' + item.key;
                return <WaggleCard className="wg-template" key={item.key} withBorder padding="md">
                  <WaggleGroup wrap="nowrap" gap="sm">
                    <Icon size={22} strokeWidth={1.6} color="var(--mantine-primary-color-filled)" />
                    <WaggleText fw={650} size="sm">{item.name}</WaggleText>
                  </WaggleGroup>
                  <WaggleStack gap={4}>
                    <WaggleText size="sm">{item.description}</WaggleText>
                    {item.version && <WaggleGroup gap="xs">
                      <WaggleBadge variant="light" tt="none">{item.version}</WaggleBadge>
                      {item.version === 'latest' && <WaggleBadge color="orange">Unpinned</WaggleBadge>}
                      {item.outdated && <WaggleBadge color="orange">Installed version differs</WaggleBadge>}
                      <WaggleText size="xs" c="dimmed">Updated {item.updated}</WaggleText>
                    </WaggleGroup>}
                  </WaggleStack>
                  <WaggleGroup gap="xs">
                    {item.docs && <WaggleActionIcon component="a" href={item.docs} variant="subtle" target="_blank" rel="noreferrer"
                      aria-label={item.name + ' documentation'}><BookOpen size={16} /></WaggleActionIcon>}
                    {item.website && <WaggleActionIcon component="a" href={item.website} variant="subtle" target="_blank" rel="noreferrer"
                      aria-label={item.name + ' website'}><Globe size={16} /></WaggleActionIcon>}
                    <WaggleButton component={Link} to={group === 'Stacks' ? '/stacks/' + item.key + '/create/?environment=' + bootstrap.id : base + path + '/'} variant="default" size="xs" aria-label={'Configure ' + item.name}
                      rightSection={<ArrowRight size={14} />}>Configure</WaggleButton>
                  </WaggleGroup>
                </WaggleCard>;
              })}
            </div>
          </Section>;
        })}
      </>}
    </WaggleStack>
  );
}
