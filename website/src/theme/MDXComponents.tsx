import React from 'react'
import Link from '@docusaurus/Link'
import Head from '@docusaurus/Head'
import MDXComponents from '@theme-original/MDXComponents'
import Shot from '../components/Shot'
import { useRelease } from '../ui'

function Channel({ preview, alternate }: { preview: boolean; alternate: string }) {
  const { stable } = useRelease()
  return (
    <div className="channel">
      {preview && (
        <Head>
          <meta name="robots" content="noindex" />
        </Head>
      )}
      <span data-pagefind-filter="version" data-pagefind-meta="channel">
        {preview ? 'Preview' : 'Stable'}
      </span>
      <span>
        {preview
          ? 'Development branch · unreleased'
          : stable + (stable === 'v1.0.39' ? ' · released as Waggle' : '')}
      </span>
      <Link to={alternate}>{preview ? 'Read stable docs' : 'View preview'} →</Link>
    </div>
  )
}
export default { ...MDXComponents, Shot, Channel }
