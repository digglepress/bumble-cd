import { z } from 'zod';
import { useResource } from '@/lib/api/client';
import { BumbleCDAlert, BumbleCDCheckbox, BumbleCDMultiSelect, BumbleCDStack, BumbleCDText } from '@/ui';

const target = z.object({ id: z.number(), name: z.string() });
const service = target.extend({
  environment: z.number(), dns: z.string(), alias: z.string(), status: z.string(),
});
export const network = target.extend({
  owner: z.number().nullable(), description: z.string(), driver: z.string(), docker_name: z.string(),
  docker_id: z.string(), encrypted: z.boolean(), attachable: z.boolean(), subnet: z.string(),
  gateway: z.string().nullable(), environments: z.number().array(), direct: z.number().array(),
  services: service.array(), used: z.boolean(),
});
export const catalog = z.object({
  networks: network.array(), environments: target.array().default([]), services: service.array(),
  environment: z.number().optional(), private: z.boolean().optional(), traffic: z.boolean().optional(),
});
export type Overlay = z.infer<typeof network>;
export type Selection = { ids: string[]; confirmed: boolean };
export const emptySelection: Selection = { ids: [], confirmed: false };

export function networkOption(n: Overlay) {
  return { value: String(n.id), label: n.name + ' (' + n.services.length + (n.services.length === 1 ? ' service)' : ' services)') };
}

export const accessNotice = 'Services on the same network can reach all listening ports unless an active policy restricts them. Credentials are not shared.';

export function NetworkPicker({ environment, value, onChange }: {
  environment: number; value: Selection; onChange: (value: Selection) => void;
}) {
  const { data, error, loading } = useResource('environments/' + environment + '/networks/', catalog);
  if (error) return <BumbleCDAlert color="red">{error.message}</BumbleCDAlert>;
  if (data && !data.private) return <BumbleCDText>Enable private networking in environment settings first.</BumbleCDText>;
  const inherited = data?.networks.filter(n => n.owner === environment || n.environments.includes(environment));
  return <BumbleCDStack>
    <BumbleCDText size="sm">From environment · {inherited?.map(n => n.name).join(', ')}</BumbleCDText>
    <BumbleCDMultiSelect searchable label="Additional networks" description="Connect only this service to the selected networks."
      placeholder="Search by network or project" disabled={loading} value={value.ids}
      data={data?.networks.filter(n => n.owner !== environment).map(networkOption) ?? []}
      onChange={ids => onChange({ ids, confirmed: false })} />
    {value.ids.length > 0 && <BumbleCDCheckbox label="Allow two-way network access" description={accessNotice}
      checked={value.confirmed} onChange={e => onChange({ ...value, confirmed: e.currentTarget.checked })} />}
  </BumbleCDStack>;
}
