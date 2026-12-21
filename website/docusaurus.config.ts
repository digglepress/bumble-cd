import type { Config } from '@docusaurus/types'
import type { ThemeConfig } from '@docusaurus/preset-classic'
import { themes } from 'prism-react-renderer'

const stable = process.env.STABLE_TAG || 'v1.0.39'
const repo = 'https://github.com/digglepress/bumble-cd'
const url = process.env.SITE_URL || 'http://localhost:3000'
const config: Config = {
  title: 'BumbleCD',
  tagline: 'Self-hosted deployment on Docker Swarm',
  url,
  baseUrl: '/',
  trailingSlash: true,
  favicon: 'bumblecd-icon.svg',
  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',
  markdown: { hooks: { onBrokenMarkdownLinks: 'throw' } },
  customFields: { stable, repo },
  presets: [
    [
      'classic',
      {
        docs: { path: '.content', sidebarPath: './sidebars.cjs', showLastUpdateTime: false },
        blog: false,
        theme: { customCss: './src/style.css' },
        sitemap: process.env.SITE_URL ? { ignorePatterns: ['/docs/preview/**'] } : false,
      },
    ],
  ],
  themeConfig: {
    colorMode: { respectPrefersColorScheme: true },
    navbar: {
      title: 'BumbleCD',
      logo: { src: 'bumblecd.png', alt: '' },
      items: [
        { label: 'Product', to: '/#product', position: 'left' },
        { label: 'Documentation', to: '/docs/', position: 'left' },
        { label: 'Releases', href: repo + '/releases', position: 'left' },
        { label: 'GitHub', href: repo, position: 'right' },
        { type: 'search', position: 'right' },
      ],
    },
    docs: { sidebar: { hideable: true } },
    footer: {
      links: [
        { label: 'Documentation', to: '/docs/' },
        { label: 'Upcoming features', to: '/docs/preview/' },
        { label: 'GitHub', href: repo },
        { label: 'Security', href: repo + '/security/policy' },
        { label: 'Apache 2.0', href: repo + '/blob/development/LICENSE' },
      ],
      copyright: 'BumbleCD · Open source software by Digglepress',
    },
    prism: {
      theme: themes.github,
      darkTheme: themes.dracula,
      additionalLanguages: ['bash', 'powershell', 'docker', 'nginx'],
    },
  } satisfies ThemeConfig,
}
export default config
