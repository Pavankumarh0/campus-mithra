// Pages opened from a kiosk QR code: just the content, no site header or footer.
export default function ShareLayout({ children }: { children: React.ReactNode }) {
  return <main className="mx-auto min-h-dvh max-w-5xl px-4 pb-10 pt-6 sm:pt-10">{children}</main>;
}
