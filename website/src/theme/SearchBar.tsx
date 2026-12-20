import React, { useEffect, useRef, useState } from 'react'
import { Search, X } from 'lucide-react'
import { useLocation } from '@docusaurus/router'
import Link from '@docusaurus/Link'
import { ActionIcon, UnstyledButton } from '../ui'

type Match = { url: string; meta: { title: string; channel: string }; excerpt: string }
type Index = {
  search: (query: string, options: unknown) => Promise<{ results: { data: () => Promise<Match> }[] }>
}
let index: Promise<Index> | undefined

function Excerpt({ html }: { html: string }) {
  return (
    <span>
      {html
        .split(/(<mark>.*?<\/mark>)/g)
        .map((part, i) => (part.startsWith('<mark>') ? <mark key={i}>{part.slice(6, -7)}</mark> : part))}
    </span>
  )
}

export default function SearchBar() {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const [matches, setMatches] = useState<Match[]>([])
  const [status, setStatus] = useState('')
  const { pathname } = useLocation()
  const [version, setVersion] = useState('Stable')
  function open() {
    setVersion(pathname.startsWith('/docs/preview/') ? 'Preview' : 'Stable')
    dialog.current?.showModal()
    input.current?.focus()
    input.current?.select()
  }
  useEffect(() => {
    dialog.current?.close()
    const shortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        open()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [pathname])
  useEffect(() => {
    setMatches([])
    if (!query.trim()) {
      setStatus('Search guides, commands and troubleshooting.')
      return
    }
    let active = true
    setStatus('Searching…')
    const timer = setTimeout(async () => {
      try {
        const src = '/pagefind/pagefind.js'
        index ??= import(/* webpackIgnore: true */ src)
        const { results } = await (await index).search(query, { filters: { version } })
        const data = await Promise.all(results.slice(0, 10).map((r) => r.data()))
        if (active) {
          setMatches(data)
          setStatus(data.length ? '' : 'No results in ' + version + '.')
        }
      } catch {
        index = undefined
        if (active) setStatus('Search index unavailable. Browse the documentation sidebar.')
      }
    }, 140)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [query, version])
  return (
    <>
      <UnstyledButton className="search-button" aria-keyshortcuts="Control+k Meta+k" onClick={open}>
        <Search size={17} />
        <span>Search docs</span>
        <kbd aria-hidden="true">Ctrl K</kbd>
      </UnstyledButton>
      <dialog
        ref={dialog}
        className="search-dialog"
        aria-label="Documentation search"
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current.close()
        }}
      >
        <header>
          <Search size={21} />
          <input
            ref={input}
            value={query}
            aria-label="Search guides"
            placeholder="Search documentation"
            onChange={(e) => setQuery(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') dialog.current?.querySelector('a')?.click()
            }}
          />
          <select
            aria-label="Search version"
            value={version}
            onChange={(e) => setVersion(e.currentTarget.value)}
          >
            <option>Stable</option>
            <option>Preview</option>
          </select>
          <ActionIcon aria-label="Close search" onClick={() => dialog.current?.close()}>
            <X size={19} />
          </ActionIcon>
        </header>
        <div aria-live="polite">
          {status && <p>{status}</p>}
          {matches.map((m) => (
            <Link key={m.url} to={m.url} onClick={() => dialog.current?.close()}>
              <strong>{m.meta.title}</strong>
              <Excerpt html={m.excerpt} />
            </Link>
          ))}
        </div>
      </dialog>
    </>
  )
}
