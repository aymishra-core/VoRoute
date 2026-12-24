import type { Metadata } from 'next'

export const metadata: Metadata = {
  title: 'Privacy — VoRoute',
  description: 'VoRoute is voice confirmation for COD orders for Indian D2C brands. This page explains how a customer name and phone number are used on the call. Contact: support@voroute.com',
}

export default function PrivacyLayout({ children }: { children: React.ReactNode }) {
  return children
}
