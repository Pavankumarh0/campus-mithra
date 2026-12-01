'use client';

import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import { NavigateView } from '@/components/NavigateView';
import { Skeleton } from '@/components/ui';
import { UnknownDestination } from '@/components/Destination';
import { parseCampusPath } from '@/lib/deeplinks';

export default function RoutePage() {
  return <Suspense fallback={<Skeleton className="h-dvh" />}><Route /></Suspense>;
}

function Route() {
  const params = useSearchParams();
  const link = parseCampusPath('/campus/route', `?${params.toString()}`);
  if (!link) return <div className="p-4"><UnknownDestination what="route" /></div>;
  return <NavigateView initialFrom={link.from ?? ''} initialTo={link.to ?? ''} initialQuery={link.q ?? ''} />;
}
