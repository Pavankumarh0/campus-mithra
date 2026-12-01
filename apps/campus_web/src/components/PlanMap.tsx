'use client';

import Link from 'next/link';
import { Navigation } from 'lucide-react';
import { CampusMap, type MapMarker } from './CampusMap';
import { GoogleCampusMap, googleMapsReady, type GeoMarker } from './GoogleCampusMap';
import { useCampus, type PlaceOption } from './RoutePlanner';
import { Skeleton } from './ui';
import { matchPlace } from '@/lib/place-match';

/** The campus map with the places a kiosk plan or answer mentions. */
export function PlanMap({ places }: { places: PlaceOption[] }) {
  const campus = useCampus();
  if (campus.loading) return <Skeleton className="h-72" />;
  const map = campus.data?.map;
  if (!map || !places.length) return null;
  const nodeAt = (id: string) => map.nodes.find((n) => n.id === id);
  const markers: MapMarker[] = places.map((p) => ({ nodeId: p.nodeId, label: p.name, tone: 'end' }));
  const geoMarkers: GeoMarker[] = places.flatMap((p) => { const n = nodeAt(p.nodeId); return n ? [{ point: n, tone: 'end' as const, label: p.name }] : []; });
  const highlight = places.map((p) => p.buildingId).filter(Boolean) as string[];
  return (
    <div className="card overflow-hidden p-2">
      {googleMapsReady(map) ? (
        <GoogleCampusMap map={map} buildings={campus.data!.buildings} markers={geoMarkers} highlightBuildingIds={highlight} fitTo={geoMarkers.map((m) => m.point)}
          className="h-72 w-full overflow-hidden rounded-[calc(var(--radius-blob)-6px)] sm:h-96" />
      ) : (
        <CampusMap map={map} buildings={campus.data!.buildings} markers={markers} highlightBuildingIds={highlight} title="Places in your plan" />
      )}
    </div>
  );
}

/** Live walking directions to a place named in a plan. */
export function NavigateLink({ place, name }: { place: PlaceOption | null; name: string }) {
  const href = place ? `/campus/route?from=__me&to=${encodeURIComponent(place.id)}` : `/campus/route?q=${encodeURIComponent(name)}`;
  return (
    <Link href={href} className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-[#1a73e8] px-4 py-2 text-sm font-bold text-white">
      <Navigation className="h-4 w-4" aria-hidden /> Navigate
    </Link>
  );
}

/** The map places for some names (plan stops), in order, without repeats. */
export function usePlanPlaces(names: string[]): { loading: boolean; places: PlaceOption[]; find: (name: string) => PlaceOption | null } {
  const campus = useCampus();
  const options = campus.data?.options ?? [];
  const find = (name: string) => (name ? matchPlace(options, name) : null);
  const places: PlaceOption[] = [];
  for (const n of names) { const p = find(n); if (p && !places.some((x) => x.id === p.id)) places.push(p); }
  return { loading: campus.loading, places, find };
}
