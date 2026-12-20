import React, { useRef } from 'react'
import { useColorMode } from '@docusaurus/theme-common'
import { Expand, X, ExternalLink } from 'lucide-react'
import { ActionIcon, UnstyledButton } from '../ui'

type Props = { name: string; alt: string; revision?: string }
export default function Shot({ name, alt, revision = 'preview' }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { colorMode } = useColorMode()
  const url = '/shots/' + revision + '/' + name + '-' + colorMode + '.png'
  return (
    <figure className="shot">
      <UnstyledButton
        className="shot-link"
        aria-label={'Expand ' + alt}
        onClick={() => dialog.current?.showModal()}
      >
        <img loading="lazy" src={url} alt={alt} />
        <span>
          <Expand size={17} />
        </span>
      </UnstyledButton>
      <dialog
        className="viewer"
        ref={dialog}
        aria-label={alt}
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current.close()
        }}
      >
        <header>
          <strong>{alt}</strong>
          <a href={url} target="_blank" rel="noreferrer" aria-label="Open original screenshot">
            <ExternalLink size={19} />
          </a>
          <ActionIcon aria-label="Close screenshot" onClick={() => dialog.current?.close()}>
            <X size={22} />
          </ActionIcon>
        </header>
        <img src={url} loading="lazy" alt={alt} />
      </dialog>
    </figure>
  )
}
