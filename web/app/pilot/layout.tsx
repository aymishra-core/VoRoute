import type { Metadata } from 'next'

export const metadata: Metadata = {
  title: 'Free pilot — VoRoute',
  description: 'See exactly how many of your COD orders would have flaked, before you ship them. No integration, no commitment, no cost.',
}

export default function PilotLayout({ children }: { children: React.ReactNode }) {
  return children
}
