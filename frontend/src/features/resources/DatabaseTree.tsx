import { useState } from 'react';
import { ChevronDown, ChevronRight, Database, Table2 } from 'lucide-react';
import { z } from 'zod';
import { request } from '@/lib/api/client';
import { WaggleAlert, WaggleButton, WaggleGroup, WaggleScrollArea, WaggleStack, WaggleText } from '@/ui';

const schema = z.object({ rows: z.array(z.object({ name: z.string(), schema_name: z.string().optional() })) });
type Item = z.infer<typeof schema>['rows'][number];
type Props = {
  path: string; csrf: string; mongo: boolean; browse: boolean;
  open: (op: string, selection: Record<string, string>) => void;
};
const system = new Set(['system', 'information_schema', 'default', 'pg_catalog', 'postgres', 'performance_schema', 'mysql', 'sys', 'config', 'local', 'admin']);

export default function DatabaseTree({ path, csrf, mongo, browse, open }: Props) {
  const [databases, setDatabases] = useState<Item[]>([]);
  const [children, setChildren] = useState<Item[]>([]);
  const [expanded, setExpanded] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');

  async function load(database = '') {
    if (busy) return;
    setExpanded('');
    setProblem('');
    setChildren([]);
    if (expanded && expanded === database) return;
    setBusy(true);
    try {
      const action = database ? mongo ? 'collections' : 'tables' : 'databases';
      const { rows } = await request(path, schema, undefined, { csrf, body: { action, database } });
      if (!database) setDatabases(rows.filter(row => !system.has(row.name.toLowerCase())));
      else {
        setExpanded(database);
        setChildren(rows);
      }
    } catch (e) { setProblem(e instanceof Error ? e.message : 'Could not load databases.'); }
    finally { setBusy(false); }
  }

  return <WaggleStack gap="xs">
    <WaggleGroup>
      <WaggleButton size="xs" variant="default" loading={busy} leftSection={<Database size={14} />} onClick={() => void load()}>
        {databases.length ? 'Refresh explorer' : 'Explore databases'}
      </WaggleButton>
    </WaggleGroup>
    {problem && <WaggleAlert color="red">{problem}</WaggleAlert>}
    {!!databases.length && <WaggleScrollArea.Autosize mah={320}>
      <WaggleStack gap={4}>
        {databases.map(({ name }) => <div key={name}>
          <WaggleButton variant="subtle" size="compact-sm" aria-expanded={expanded === name}
            leftSection={expanded === name ? <ChevronDown size={14} /> : <ChevronRight size={14} />} onClick={() => void load(name)}>{name}</WaggleButton>
          {expanded === name && <WaggleStack gap={4} pl="xl">
            {!children.length && <WaggleText size="sm">No tables or collections.</WaggleText>}
            {children.map(row => {
              const label = [row.schema_name, row.name].filter(Boolean).join('.');
              const target = { database: name, schema: row.schema_name ?? '', [mongo ? 'collection' : 'table']: row.name };
              return <WaggleGroup key={label} gap={6}>
                <Table2 size={14} />
                <WaggleText size="sm">{label}</WaggleText>
                <WaggleButton size="compact-xs" variant="light" onClick={() => open(mongo ? 'indexes' : 'structure', target)}>{mongo ? 'Indexes' : 'Structure'}</WaggleButton>
                {browse && <WaggleButton size="compact-xs" variant="subtle" onClick={() => open('rows', target)}>Browse</WaggleButton>}
              </WaggleGroup>;
            })}
          </WaggleStack>}
        </div>)}
      </WaggleStack>
    </WaggleScrollArea.Autosize>}
  </WaggleStack>;
}
