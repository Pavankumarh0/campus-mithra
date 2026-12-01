'use client';

import { useState } from 'react';
import { MapPin, Trash2 } from 'lucide-react';
import { Button, ErrorBox, Modal, Notice } from '@/components/ui';
import biet from '@/data/biet-campus.json';
import { adminListBuildings, adminListPlaces, clearCampus, removeBuildings, replaceCampus } from '@/lib/admin-data';
import { getCampusMap, type Building } from '@/lib/data';
import { friendlyError } from '@/lib/errors';
import type { CampusMap } from '@/lib/navigation';

const BUILDINGS = biet.buildings as Building[];
const REMOVE_IDS = biet.removedBuildingIds;
const MAP = biet.map as CampusMap;

function download(name: string, value: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** Empties the whole map so the buildings and routes can be drawn by hand. */
export function ClearCampusMap({ buildings, paths, onCleared }: { buildings: Building[]; paths: number; onCleared: (map: CampusMap | null) => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function clear() {
    setBusy(true); setError(null);
    try {
      const [map, all, places] = await Promise.all([getCampusMap(), adminListBuildings(), adminListPlaces()]);
      download(`campus-backup-${new Date().toISOString().slice(0, 10)}.json`, { map, buildings: all, places });
      const next = await clearCampus(map, all, places);
      setOpen(false);
      onCleared(next);
    } catch (e) { setError(friendlyError(e)); } finally { setBusy(false); }
  }

  return <>
    <Button variant="danger" onClick={() => setOpen(true)}><Trash2 className="h-4 w-4" /> Clear map</Button>
    <Modal open={open} onClose={() => { if (!busy) setOpen(false); }} title="Clear the whole map">
      <div className="space-y-4 text-sm">
        {error && <ErrorBox message={error} />}
        <p>This deletes <strong>all {buildings.length} buildings</strong> and <strong>all {paths} path points</strong> with their walkways, for the website, the app and the kiosk.</p>
        <ul className="max-h-40 list-disc space-y-1 overflow-y-auto pl-5">{buildings.map((b) => <li key={b.id}>{b.name}</li>)}</ul>
        <p>Rooms are hidden, not deleted. The map&apos;s place on the satellite view and its scale stay. A backup is downloaded first.</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" disabled={busy} onClick={() => setOpen(false)}>Cancel</Button>
          <Button variant="danger" busy={busy} onClick={clear}>Back up and clear</Button>
        </div>
      </div>
    </Modal>
  </>;
}

/** Takes the buildings an earlier "Load BIET" added off the map again. */
export function RemoveBietBuildings({ buildings, onRemoved }: { buildings: Building[]; onRemoved: (map: CampusMap | null, removed: number) => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const there = buildings.filter((b) => REMOVE_IDS.includes(b.id));
  if (!there.length) return null;

  async function remove() {
    setBusy(true); setError(null);
    try {
      const [map, all, places] = await Promise.all([getCampusMap(), adminListBuildings(), adminListPlaces()]);
      download(`campus-backup-${new Date().toISOString().slice(0, 10)}.json`, { map, buildings: all, places });
      const r = await removeBuildings(REMOVE_IDS, map, all);
      setOpen(false);
      onRemoved(r.map, r.removed);
    } catch (e) { setError(friendlyError(e)); } finally { setBusy(false); }
  }

  return <>
    <Button variant="danger" onClick={() => setOpen(true)}><Trash2 className="h-4 w-4" /> Remove {there.length} loaded buildings</Button>
    <Modal open={open} onClose={() => { if (!busy) setOpen(false); }} title="Remove loaded buildings">
      <div className="space-y-4 text-sm">
        {error && <ErrorBox message={error} />}
        <p>These buildings are deleted from the website, the app and the kiosk, with their entrance points:</p>
        <ul className="list-disc space-y-1 pl-5">{there.map((b) => <li key={b.id}>{b.name}</li>)}</ul>
        <p>Walkways, other buildings and rooms stay. A backup is downloaded first. Save any unsaved map changes before this.</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" disabled={busy} onClick={() => setOpen(false)}>Cancel</Button>
          <Button variant="danger" busy={busy} onClick={remove}>Back up and remove</Button>
        </div>
      </div>
    </Modal>
  </>;
}

/** Puts BIET Davanagere on the campus map, replacing whichever campus is there. */
export function LoadBietCampus({ onLoaded }: { onLoaded: (map: CampusMap) => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    setBusy(true); setError(null);
    try {
      const [map, buildings, places] = await Promise.all([getCampusMap(), adminListBuildings(), adminListPlaces()]);
      download(`campus-backup-${new Date().toISOString().slice(0, 10)}.json`, { map, buildings, places });
      await replaceCampus(MAP, BUILDINGS, buildings, places);
      setOpen(false);
      onLoaded(MAP);
    } catch (e) { setError(friendlyError(e)); } finally { setBusy(false); }
  }

  return <>
    <Button variant="secondary" onClick={() => setOpen(true)}><MapPin className="h-4 w-4" /> Load BIET Davanagere</Button>
    <Modal open={open} onClose={() => { if (!busy) setOpen(false); }} title="Load BIET Davanagere">
      <div className="space-y-4 text-sm">
        {error && <ErrorBox message={error} />}
        <p>This replaces the campus map for the website, the app and the kiosk with BIET: <strong>{MAP.edges.length} walkways</strong> placed on the satellite view, with no buildings. Add the buildings yourself.</p>
        <ul className="list-disc space-y-1 pl-5">
          <li>A backup of the current map, buildings and rooms is downloaded first.</li>
          <li>Other buildings and rooms are hidden, not deleted. You can publish them again in Buildings and rooms.</li>
        </ul>
        <Notice tone="amber">Paths come from OpenStreetMap: walk them before visitors rely on them.</Notice>
        <p className="text-xs text-slate-600">{biet.source}</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" disabled={busy} onClick={() => setOpen(false)}>Cancel</Button>
          <Button busy={busy} onClick={load}>Back up and load BIET</Button>
        </div>
      </div>
    </Modal>
  </>;
}
