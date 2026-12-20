import React, { type ReactNode } from 'react'
import * as Mantine from '@mantine/core'
import useDocusaurusContext from '@docusaurus/useDocusaurusContext'
import '@mantine/core/styles/baseline.layer.css'
import '@mantine/core/styles/default-css-variables.layer.css'
import '@mantine/core/styles/global.layer.css'
import '@mantine/core/styles/UnstyledButton.layer.css'
import '@mantine/core/styles/ActionIcon.layer.css'
import '@mantine/core/styles/Button.layer.css'
import '@mantine/core/styles/Group.layer.css'

const theme = Mantine.createTheme({
  primaryColor: 'ocean',
  primaryShade: 7,
  defaultRadius: 'sm',
  colors: {
    ocean: [
      '#eef5ff',
      '#daeaff',
      '#adcaff',
      '#7aaaff',
      '#488aff',
      '#246bfa',
      '#1055e6',
      '#0647cc',
      '#053bb1',
      '#012b8a',
    ],
  },
  fontFamily: 'var(--ifm-font-family-base)',
  components: {
    Button: Mantine.Button.extend({ defaultProps: { size: 'md', radius: 6 } }),
    ActionIcon: Mantine.ActionIcon.extend({
      defaultProps: { variant: 'subtle', color: 'var(--ink)', size: 'lg' },
    }),
  },
})
export function BrandProvider({ children }: { children: ReactNode }) {
  return <Mantine.MantineProvider theme={theme}>{children}</Mantine.MantineProvider>
}
export const { Button, ActionIcon, UnstyledButton, CopyButton, Group } = Mantine

export function useRelease() {
  return useDocusaurusContext().siteConfig.customFields as { stable: string; repo: string }
}
