import type { Metadata } from 'next'

export const metadata: Metadata = {
  title: 'Free pilot — VoRoute',
  description: 'VoRoute is voice confirmation for COD orders for Indian D2C brands. A free pilot reports which orders confirmed, declined, or were unreachable. Contact: support@voroute.com',
}

export default function PilotLayout({ children }: { children: React.ReactNode }) {
  return children
}
