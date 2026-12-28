// Each CI suite owns a separate three-node lab. Keep scenarios that share
// services (especially Stack failure, DNS isolation and recovery) together.
export const suites = {
  routing: ['routing'],
  networking: ['networks', 'jobs'],
  scaling: ['scaling', 'stateful', 'sentinel'],
  operations: ['ops', 'workloads', 'storage'],
};

export function selectScenarios(args) {
  const [flag, value] = args;
  const all = Object.values(suites).flat();
  if (!args.length) return all;
  if (flag === '--suite' && args.length === 2 && Object.hasOwn(suites, value)) {
    return suites[value];
  }
  if (args.length === 1) {
    if (flag === '--replica-failure') return ['replica'];
    if (flag === '--recovery-only') return ['recovery'];
    const focused = all.find(scenario => flag === '--' + scenario + '-only');
    if (focused) return [focused];
  }
  if (flag === '--storage-only' && args.length === 2 && ['garage', 'silo'].includes(value)) {
    return ['storage'];
  }
  throw new Error('Invalid Swarm test selection. Expected --suite ' + Object.keys(suites).join('|') + ' or a focused test.');
}
