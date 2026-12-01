'use client';

import { useEffect, useMemo, useRef, useState, type ComponentType } from 'react';
import {
  Accessibility, ArrowDownUp, ArrowUp, ArrowUpLeft, ArrowUpRight, ChevronDown, ChevronUp, CornerUpLeft, CornerUpRight,
  Footprints, LocateFixed, MapPin, Navigation, Pencil, Undo2, X,
} from 'lucide-react';
import { CampusMap, type MapMarker } from './CampusMap';
import { GoogleCampusMap, googleMapsReady, type GeoMarker } from './GoogleCampusMap';
import { MY_LOCATION, PlaceSelect, useCampus } from './RoutePlanner';
import { Spinner } from './ui';
import { toLatLng, toPlan, type PlanPoint } from '@/lib/geo';
import { progress, routeFromPosition, splitRoute, type Plan } from '@/lib/liveNav';
import { findRoute } from '@/lib/navigation';
import { useLivePosition } from '@/lib/useLivePosition';
import { matchPlace } from '@/lib/place-match';

// Opened from a kiosk route QR: a full-screen map with a route overview, and
// "Start" for turn-by-turn directions from the phone's own GPS, laid out like
// a phone navigation app (instruction banner on top, trip sheet at the bottom).

const GREEN = '#0b7a4b';
const BLUE = '#1a73e8';

type Icon = ComponentType<{ className?: string; 'aria-hidden'?: boolean }>;
function turnIcon(text: string, arrive = false): Icon {
  const t = text.toLowerCase();
  if (arrive || t.includes('arrived')) return MapPin;
  if (t.includes('turn around')) return Undo2;
  if (t.includes('bear left')) return ArrowUpLeft;
  if (t.includes('bear right')) return ArrowUpRight;
  if (t.includes('left')) return CornerUpLeft;
  if (t.includes('right')) return CornerUpRight;
  if (t.startsWith('start')) return Navigation;
  return ArrowUp;
}

/** Direction (degrees from north) of the route where the walker is. */
function headingAlong(map: Parameters<typeof toLatLng>[0], points: PlanPoint[], here: PlanPoint): number | null {
  let best = -1, bestD = Infinity;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i];
    const vx = b.x - a.x, vy = b.y - a.y, len2 = vx * vx + vy * vy;
    const t = len2 ? Math.max(0, Math.min(1, ((here.x - a.x) * vx + (here.y - a.y) * vy) / len2)) : 0;
    const d = Math.hypot(here.x - (a.x + t * vx), here.y - (a.y + t * vy));
    if (d < bestD) { bestD = d; best = i; }
  }
  if (best < 0) return null;
  const A = toLatLng(map, points[best - 1]), B = toLatLng(map, points[best]);
  const r = Math.PI / 180, f1 = A.lat * r, f2 = B.lat * r, dl = (B.lng - A.lng) * r;
  const y = Math.sin(dl) * Math.cos(f2), x = Math.cos(f1) * Math.sin(f2) - Math.sin(f1) * Math.cos(f2) * Math.cos(dl);
  return (Math.atan2(y, x) / r + 360) % 360;
}

const arrival = (minutes: number) =>
  new Date(Date.now() + minutes * 60_000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

export function NavigateView({ initialFrom = '', initialTo = '', initialQuery = '' }: { initialFrom?: string; initialTo?: string; initialQuery?: string }) {
  const campus = useCampus();
  const [from, setFrom] = useState(initialFrom);
  const [to, setTo] = useState(initialTo);
  const [stepFree, setStepFree] = useState(false);
  const [editing, setEditing] = useState(false);
  const [showSteps, setShowSteps] = useState(false);
  const [beforeStart, setBeforeStart] = useState(initialFrom);
  const autoStarted = useRef(false);

  const options = campus.data?.options ?? [];
  const fromOpt = options.find((o) => o.id === from);
  const toOpt = options.find((o) => o.id === to);
  const map = campus.data?.map;
  const route = useMemo(() => (map && fromOpt && toOpt ? findRoute(map, fromOpt.nodeId, toOpt.nodeId, { accessibleOnly: stepFree }) : null),
    [map, fromOpt, toOpt, stepFree]);

  // Live directions from the phone's position (same logic as the route planner).
  const navigating = from === MY_LOCATION && !!map?.geo;
  // A shared route asks for the location the moment the page opens, while the
  // campus map is still loading, so the first fix is usually there already.
  const [exited, setExited] = useState(false);
  const warmUp = !exited && !!(initialTo || initialQuery);
  const position = useLivePosition((navigating && !!toOpt) || warmUp);
  const here = map?.geo && position.fix ? toPlan({ ...map, geo: map.geo }, position.fix) : null;
  const [plan, setPlan] = useState<Plan | null>(null);
  const lastPlanAt = useRef(0);
  useEffect(() => { setPlan(null); lastPlanAt.current = 0; }, [to, stepFree, from]);
  const prog = map && here && plan?.status === 'ok' ? progress(map, plan.live, here) : null;
  useEffect(() => {
    if (!map || !here || !toOpt) return;
    const needs = !plan || plan.status !== 'ok' || prog?.offRoute;
    if (!needs || Date.now() - lastPlanAt.current < 5000) return;
    lastPlanAt.current = Date.now();
    setPlan(routeFromPosition(map, here, toOpt.nodeId, { accessibleOnly: stepFree }));
  }, [map, here, toOpt, stepFree, plan, prog?.offRoute]);
  const live = navigating && plan?.status === 'ok' ? plan.live : null;

  // A link that names the place ("?q=canteen"): find it on the map.
  const [unmatched, setUnmatched] = useState(false);
  const queried = useRef(false);
  useEffect(() => {
    if (queried.current || !campus.data || initialTo || !initialQuery) return;
    queried.current = true;
    const hit = matchPlace(campus.data.options, initialQuery);
    if (hit) setTo(hit.id); else setUnmatched(true);
  }, [campus.data, initialTo, initialQuery]);

  // Like a phone maps app: a shared route starts from where you are, at once.
  useEffect(() => {
    if (autoStarted.current || !map?.geo || !to || !(initialTo || initialQuery)) return;
    autoStarted.current = true;
    setBeforeStart(initialFrom);
    setFrom(MY_LOCATION);
  }, [map, to, initialTo, initialQuery, initialFrom]);
  const heading = map?.geo && live && here ? headingAlong({ ...map, geo: map.geo }, live.points, here) : null;

  if (campus.loading) return <div className="grid h-dvh place-items-center bg-slate-100"><Spinner label="Loading the campus map" /></div>;
  if (campus.error || !map) {
    return (
      <div className="grid h-dvh place-items-center p-6 text-center">
        <p className="max-w-sm text-slate-700">{campus.error ?? 'The campus map is not set up yet. Ask at the help desk.'}</p>
      </div>
    );
  }

  const start = () => { setExited(false); setBeforeStart(from); setFrom(MY_LOCATION); setEditing(false); setShowSteps(false); };
  const exit = () => { setExited(true); setFrom(beforeStart === MY_LOCATION ? '' : beforeStart); };

  const nodeAt = (id: string) => map.nodes.find((n) => n.id === id);
  const markers: MapMarker[] = [];
  if (fromOpt && !navigating) markers.push({ nodeId: fromOpt.nodeId, label: fromOpt.name, tone: 'start' });
  if (toOpt) markers.push({ nodeId: toOpt.nodeId, label: toOpt.name, tone: 'end' });
  const geoMarkers: GeoMarker[] = markers.flatMap((m) => { const n = nodeAt(m.nodeId); return n ? [{ point: n, tone: m.tone === 'end' ? 'end' as const : 'start' as const, label: m.label }] : []; });
  // While walking, the blue line starts where you are and shrinks behind you.
  const split = live && prog ? splitRoute(live, prog.alongM) : null;
  const routePoints = split?.ahead ?? live?.points ?? (!navigating ? route?.nodeIds.flatMap((id) => { const n = nodeAt(id); return n ? [n] : []; }) : null) ?? null;
  const google = googleMapsReady(map);

  // --- what the banner and sheet say ------------------------------------------
  const arrived = plan?.status === 'arrived' || !!prog?.arrived;
  let banner: { icon: Icon; big: string; small: string } | null = null;
  if (navigating && prog && !arrived) {
    const rest = prog.next.text.replace(/^In \d+ m, /, '').replace(/ now$/, '');
    const words = rest.charAt(0).toUpperCase() + rest.slice(1);
    banner = prog.next.inM < 10
      ? { icon: turnIcon(rest, prog.next.kind === 'arrive'), big: words, small: 'now' }
      : { icon: turnIcon(rest, prog.next.kind === 'arrive'), big: `${Math.round(prog.next.inM / 5) * 5} m`, small: words };
  } else if (navigating && arrived) {
    banner = { icon: MapPin, big: 'You have arrived', small: toOpt?.name ?? '' };
  }

  let status: string | null = null;
  if (navigating) {
    if (position.status === 'asking' || (position.status === 'tracking' && !plan)) status = 'Finding your location... allow location access if asked.';
    else if (position.status === 'denied') status = 'Location access is blocked. Allow it in your browser settings, or exit and follow the route overview.';
    else if (position.status === 'unavailable') status = 'This browser cannot share your location. Exit and follow the route overview.';
    else if (position.status === 'error') status = position.message;
    else if (plan?.status === 'off_campus') status = `You are about ${plan.distanceM} m from the nearest campus path. Directions start once you are on campus.`;
    else if (plan?.status === 'no_route') status = `There is no mapped path from here to ${toOpt?.name ?? 'there'} yet.`;
  }
  const weakGps = navigating && position.fix && position.fix.accuracyM > 35;

  const minutes = navigating ? prog?.minutes : route?.minutes;
  const meters = navigating ? prog?.remainingM : route?.distanceM;
  const steps = navigating ? live?.route.steps ?? [] : route?.steps ?? [];

  return (
    <div className="relative h-dvh w-full bg-slate-200">
      {/* map */}
      <div className="absolute inset-0">
        {google ? (
          <GoogleCampusMap map={map} buildings={campus.data!.buildings} routePoints={routePoints} markers={geoMarkers}
            me={navigating && position.fix ? position.fix : null} followMe={navigating && !!position.fix} nav heading={heading} walkedPoints={split?.walked ?? null}
            highlightBuildingIds={[toOpt?.buildingId].filter(Boolean) as string[]} onBuildingClick={navigating ? undefined : (id) => setTo(id)}
            className="h-full w-full" />
        ) : (
          <div className="grid h-full w-full place-items-center overflow-hidden bg-[#f3ede2] p-2 pb-56 pt-32">
            <CampusMap map={map} buildings={campus.data!.buildings} route={live ? null : route} markers={markers}
              highlightBuildingIds={[toOpt?.buildingId].filter(Boolean) as string[]} onBuildingClick={navigating ? undefined : (id) => setTo(id)}
              title={map.name ?? 'Campus map'} me={navigating ? here : null} livePath={split?.ahead ?? live?.points ?? null}
              className="max-h-full w-full" />
          </div>
        )}
      </div>

      {/* top: instruction banner while navigating, from/to card otherwise */}
      <div className="pointer-events-none absolute inset-x-0 top-0 p-3">
        {banner ? (
          <div className="pointer-events-auto flex items-center gap-4 rounded-2xl p-4 text-white shadow-lg" style={{ background: GREEN }} aria-live="polite">
            <banner.icon className="h-12 w-12 shrink-0" aria-hidden />
            <div className="min-w-0">
              <p className="text-3xl font-extrabold leading-tight">{banner.big}</p>
              {banner.small && <p className="line-clamp-2 text-base font-semibold text-white/90">{banner.small}</p>}
            </div>
          </div>
        ) : !navigating && (
          <button type="button" onClick={() => setEditing(true)}
            className="pointer-events-auto flex w-full items-center gap-3 rounded-2xl bg-white p-3 text-left shadow-lg">
            <span className="flex flex-col items-center gap-1 pl-1" aria-hidden>
              <span className="h-3 w-3 rounded-full border-2 border-slate-500" />
              <span className="h-4 w-0.5 bg-slate-300" />
              <MapPin className="h-4 w-4 text-red-600" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm text-slate-600">{fromOpt?.name ?? 'Choose a start'}</span>
              <span className="mt-1.5 block truncate font-semibold text-slate-900">{toOpt?.name ?? 'Choose a destination'}</span>
            </span>
            <Pencil className="h-4 w-4 shrink-0 text-slate-500" aria-label="Change" />
          </button>
        )}
      </div>

      {/* bottom sheet */}
      <div className="absolute inset-x-0 bottom-0 max-h-[70dvh] overflow-y-auto rounded-t-3xl bg-white px-5 pb-6 pt-2 shadow-[0_-6px_24px_rgba(0,0,0,0.18)]">
        <div className="mx-auto mb-3 h-1.5 w-10 rounded-full bg-slate-300" aria-hidden />

        {editing && !navigating ? (
          <div className="space-y-3">
            <PlaceSelect id="nav-from" label="From" value={from} onChange={setFrom} options={options} />
            <div className="flex justify-center">
              <button onClick={() => { setFrom(to); setTo(from); }} className="rounded-full border border-slate-200 p-1.5 text-slate-500" aria-label="Swap start and destination">
                <ArrowDownUp className="h-4 w-4" />
              </button>
            </div>
            <PlaceSelect id="nav-to" label="To" value={to} onChange={setTo} options={options} />
            <label className="flex items-center gap-2 text-sm text-slate-700">
              <input type="checkbox" checked={stepFree} onChange={(e) => setStepFree(e.target.checked)} className="h-4 w-4" />
              <Accessibility className="h-4 w-4 text-slate-500" aria-hidden /> Step-free route only
            </label>
            <button onClick={() => setEditing(false)} className="w-full rounded-full py-3 font-bold text-white" style={{ background: BLUE }}>Done</button>
          </div>
        ) : (
          <>
            <div className="flex items-center gap-3">
              <div className="min-w-0 flex-1">
                {minutes != null && meters != null && !arrived ? (
                  <>
                    <p className="text-2xl font-extrabold" style={{ color: GREEN }}>{minutes} min <span className="text-lg font-semibold text-slate-500">({meters} m)</span></p>
                    <p className="flex items-center gap-1.5 truncate text-sm text-slate-600">
                      <Footprints className="h-4 w-4 shrink-0" aria-hidden />
                      {navigating ? `Arrive ${arrival(minutes)}` : 'Walking'}{toOpt ? ` · ${toOpt.name}` : ''}
                    </p>
                  </>
                ) : arrived ? (
                  <p className="text-2xl font-extrabold" style={{ color: GREEN }}>You&apos;re here</p>
                ) : (
                  <p className="font-semibold text-slate-700">
                    {!toOpt ? 'Choose where you want to go.' : fromOpt && toOpt && !route
                      ? (stepFree ? 'No step-free route is mapped here. Untick "Step-free".' : 'These places are not connected on the campus map yet.')
                      : navigating ? 'Getting directions...' : 'Choose a starting place.'}
                  </p>
                )}
              </div>
              {navigating ? (
                <button onClick={exit} className="flex shrink-0 items-center gap-1.5 rounded-full bg-red-600 px-5 py-3 font-bold text-white" aria-label="Exit navigation and show the route overview">
                  <X className="h-5 w-5" aria-hidden /> Exit
                </button>
              ) : map.geo && toOpt ? (
                <button onClick={start} className="flex shrink-0 items-center gap-1.5 rounded-full px-6 py-3 font-bold text-white shadow" style={{ background: BLUE }}>
                  <Navigation className="h-5 w-5" aria-hidden /> Start
                </button>
              ) : null}
            </div>

            {unmatched && <p className="mt-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">&quot;{initialQuery}&quot; is not on the campus map yet. Tap the top card to choose a place.</p>}
            {status && <p className="mt-3 flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">{position.status === 'asking' && <Spinner label="" />}{status}</p>}
            {weakGps && <p className="mt-2 flex items-center gap-1.5 text-xs font-semibold text-amber-700"><LocateFixed className="h-3.5 w-3.5" aria-hidden /> Weak GPS signal (within {position.fix!.accuracyM} m). Step outside or wait a moment.</p>}
            {navigating && prog?.offRoute && <p className="mt-2 text-sm font-semibold text-amber-700">Re-routing...</p>}
            {!navigating && !map.geo && toOpt && <p className="mt-2 text-xs text-slate-500">Live GPS directions start working once the campus map is placed on Google Maps. Follow the steps below.</p>}

            {steps.length > 0 && (
              <>
                <button onClick={() => setShowSteps(!showSteps)} className="mt-4 flex w-full items-center justify-between rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-800">
                  {showSteps ? 'Hide steps' : `Steps (${steps.length})`}
                  {showSteps ? <ChevronDown className="h-4 w-4" aria-hidden /> : <ChevronUp className="h-4 w-4" aria-hidden />}
                </button>
                {showSteps && (
                  <ol className="mt-2 divide-y divide-slate-100">
                    {steps.map((s, i) => {
                      const I = turnIcon(s.text, i === steps.length - 1);
                      return (
                        <li key={i} className="flex items-start gap-3 py-3">
                          <I className="mt-0.5 h-5 w-5 shrink-0 text-slate-700" aria-hidden />
                          <span className="flex-1 text-sm text-slate-800">{s.text}</span>
                          {s.distanceM > 0 && <span className="shrink-0 text-xs text-slate-500">{s.distanceM} m</span>}
                        </li>
                      );
                    })}
                  </ol>
                )}
              </>
            )}
            {navigating && <p className="mt-4 text-center text-xs text-slate-500">Your location stays on this phone. Campus Mithra does not store it.</p>}
          </>
        )}
      </div>
    </div>
  );
}
