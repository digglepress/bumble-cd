import React, { useState } from 'react'
import Layout from '@theme/Layout'
import useBrokenLinks from '@docusaurus/useBrokenLinks'
import Link from '@docusaurus/Link'
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Copy,
  GitBranch,
  Layers,
  Database,
  Server,
  Globe,
  Activity,
} from 'lucide-react'
import { ActionIcon, Button, CopyButton, Group, UnstyledButton, useRelease } from '../ui'
import Cluster from '../components/Cluster'
import Shot from '../components/Shot'

const screens = [
  ['Dashboard', 'dashboard', 'Review deployments and server health across your projects.', 'concepts'],
  [
    'Services',
    'environment',
    'See which applications are running and where they route traffic.',
    'first-service',
  ],
  [
    'Domains',
    'domains',
    'Connect several hostnames to the same service with automatic HTTPS.',
    'domains',
  ],
  [
    'Backups',
    'database-backups',
    'Schedule database backups, then restore a copy into a fresh database.',
    'backups',
  ],
  [
    'Stacks',
    'stack-plan',
    'Review a plan for several new services before creating them together.',
    'stacks',
  ],
  ['Monitoring', 'monitoring', 'Track replica activity and resource usage over time.', 'monitoring'],
]
const guides = [
  {
    icon: GitBranch,
    title: 'Deploy from Git',
    text: 'Connect GitHub, GitLab or Bitbucket. Choose a branch, build a Dockerfile and follow the rollout.',
    link: 'git',
  },
  {
    icon: Database,
    title: 'Run stateful services',
    text: 'Manage PostgreSQL, Redis and other databases. Keep files in SILO or Garage and send backups to S3.',
    link: 'catalog',
  },
  {
    icon: Globe,
    title: 'Connect a domain',
    text: 'Point DNS to your manager. Caddy issues certificates and Traefik sends requests to your containers.',
    link: 'domains',
  },
  {
    icon: Layers,
    title: 'Reuse a Stack',
    text: 'Save a service once, change a few values and compare the plan for staging and production.',
    link: 'stacks',
  },
  {
    icon: Server,
    title: 'Add a worker',
    text: 'Start with one Linux host. Connect additional nodes over SSH when your workloads need more room.',
    link: 'servers',
  },
  {
    icon: Activity,
    title: 'Recover a deployment',
    text: 'Read the logs from a replica, compare deployment history and roll back to a working image.',
    link: 'rollouts',
  },
]

function Tour() {
  useBrokenLinks().collectAnchor('product')
  const [current, setCurrent] = useState(0)
  const [label, name, description, guide] = screens[current]
  return (
    <section id="product" className="band tour">
      <div className="wrap">
        <div className="section-head">
          <h2>Inside BumbleCD</h2>
          <Link to="/docs/preview/">
            Preview documentation <ArrowUpRight size={17} />
          </Link>
        </div>
        <div className="switcher" role="group" aria-label="Product tour">
          {screens.map(([title], n) => (
            <UnstyledButton key={title} aria-pressed={current === n} onClick={() => setCurrent(n)}>
              {title}
            </UnstyledButton>
          ))}
        </div>
        <div className="tour-caption" aria-live="polite">
          <span>{description}</span>
          <Link to={'/docs/preview/' + guide + '/'}>
            Read guide <ArrowRight size={16} />
          </Link>
        </div>
        <Shot key={name} name={name} alt={label + ' in the BumbleCD preview'} />
      </div>
    </section>
  )
}

export default function Home() {
  const { stable, repo } = useRelease()
  const install =
    'curl -fsSL ' +
    repo +
    '/releases/download/' +
    stable +
    '/install.sh | sudo bash -s -- --repo digglepress/bumble-cd --version ' +
    stable
  return (
    <Layout
      title="Deploy on your own servers"
      description="Self-host applications, databases and object storage on Docker Swarm. Explore BumbleCD, install the latest release and read the guides."
    >
      <main className="home">
        <div className="wrap hero">
          <div className="pitch">
            <a className="latest" href={repo + '/releases/tag/' + stable}>
              <span />
              Latest release {stable}
              {stable === 'v1.0.39' ? ' · Waggle' : ''} <ArrowUpRight size={15} />
            </a>
            <h1>
              Deploy on your
              <br />
              <em>own servers.</em>
            </h1>
            <p>
              BumbleCD is an open-source control plane for Docker Swarm. Deploy applications, manage
              databases and back up your data from one dashboard.
            </p>
            <Group gap={14}>
              <Button component={Link} to="/docs/install/" rightSection={<ArrowRight size={19} />}>
                Get started
              </Button>
              <Button
                component="a"
                href={repo}
                variant="outline"
                className="secondary"
                rightSection={<ArrowUpRight size={18} />}
              >
                View on GitHub
              </Button>
            </Group>
            <div className="command">
              <span aria-hidden="true">$</span>
              <code>{install}</code>
              <CopyButton value={install}>
                {({ copied, copy }) => (
                  <ActionIcon aria-label={copied ? 'Copied' : 'Copy install command'} onClick={copy}>
                    {copied ? <Check size={18} /> : <Copy size={17} />}
                  </ActionIcon>
                )}
              </CopyButton>
            </div>
            <small>
              1 vCPU and 1 GiB RAM for the control plane.{' '}
              <Link to="/docs/install/#prepare-the-manager">Requirements</Link>
            </small>
          </div>
          <Cluster />
        </div>
        <Tour />
        <section className="wrap guides">
          <h2>From first deploy to daily operations</h2>
          <div>
            {guides.map(({ title, icon: Icon, text, link }) => (
              <Link key={link} to={'/docs/' + link + '/'}>
                <Icon size={27} />
                <h3>
                  {title} <ArrowUpRight size={19} />
                </h3>
                <p>{text}</p>
              </Link>
            ))}
          </div>
        </section>
        <section className="band">
          <div className="wrap bottom">
            <div>
              <h2>Built on Docker Swarm</h2>
              <p>
                The manager runs the dashboard and queues deployments. Swarm schedules replicas on
                available nodes. Your apps and data stay on infrastructure you choose.
              </p>
              <Link to="/docs/architecture/">
                Explore the architecture <ArrowRight size={18} />
              </Link>
            </div>
            <div>
              <h2>Open under Apache 2.0</h2>
              <p>
                Run BumbleCD yourself, inspect the code or contribute a fix. Start with a local demo,
                then try a disposable three-node cluster.
              </p>
              <Link to="/docs/preview/development/">
                Set up a development environment <ArrowRight size={18} />
              </Link>
            </div>
          </div>
        </section>
      </main>
    </Layout>
  )
}
