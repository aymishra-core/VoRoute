import type { Metadata } from 'next'

export const metadata: Metadata = {
  title: 'Privacy — VoRoute',
  description: 'VoRoute uses a customer’s name and phone number, sent by the merchant, to place an automated cash-on-delivery confirmation call.',
}

export default function PrivacyLayout({ children }: { children: React.ReactNode }) {
  return children
}
