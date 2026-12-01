// Full-screen navigation (opened from a kiosk route QR): the map fills the phone.
export default function NavLayout({ children }: { children: React.ReactNode }) {
  return <main className="h-dvh w-full overflow-hidden">{children}</main>;
}
