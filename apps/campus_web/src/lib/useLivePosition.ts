'use client';

import { useEffect, useState } from 'react';

export type LiveStatus = 'off' | 'asking' | 'tracking' | 'denied' | 'unavailable' | 'error';
export interface Fix { lat: number; lng: number; accuracyM: number; at: number }

/**
 * Watches the device's position while `enabled`. The position is only kept in
 * this page's memory for live directions: it is never stored or sent to the
 * server. Stops the GPS as soon as guidance ends or the page closes.
 *
 * Fast first fix: a quick, rough position (the phone's recent fix or Wi-Fi /
 * mobile network) shows in a second or two, while the precise GPS watch runs
 * alongside and takes over as soon as it is at least as accurate.
 */
export function useLivePosition(enabled: boolean): { status: LiveStatus; fix: Fix | null; message: string | null } {
  const [status, setStatus] = useState<LiveStatus>('off');
  const [fix, setFix] = useState<Fix | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) { setStatus('off'); setFix(null); return; }
    if (typeof navigator === 'undefined' || !('geolocation' in navigator)) { setStatus('unavailable'); return; }
    setStatus('asking');
    setMessage(null);
    let alive = true, have = false, precise = false;
    const toFix = (p: GeolocationPosition): Fix =>
      ({ lat: p.coords.latitude, lng: p.coords.longitude, accuracyM: Math.round(p.coords.accuracy), at: p.timestamp });

    // 1. Quick and rough: accepted only until a GPS fix arrives. Only a fresh
    // one (10 s): an older cached fix is where the phone WAS - a visitor who
    // walked from the library to the placements office was shown at the library.
    navigator.geolocation.getCurrentPosition(
      (p) => {
        if (!alive || precise) return;
        have = true;
        setFix(toFix(p));
        setStatus('tracking');
      },
      () => { /* the GPS watch below reports problems */ },
      { enableHighAccuracy: false, maximumAge: 10_000, timeout: 4000 },
    );

    // 2. Precise and live: every GPS update, as often as the phone gives them.
    // Always the newest one: the phone's own GPS is where it is now, even when
    // it reports a wider circle than the rough fix claimed.
    const id = navigator.geolocation.watchPosition(
      (p) => {
        if (!alive) return;
        setFix(toFix(p));
        precise = true;
        have = true;
        setStatus('tracking');
        setMessage(null);
      },
      (err) => {
        if (!alive) return;
        if (err.code === err.PERMISSION_DENIED) setStatus('denied');
        else if (!have) {     // keep going with the rough fix if there is one
          setStatus('error');
          setMessage(err.code === err.TIMEOUT ? 'Getting your position is taking long - step outside or near a window.' : 'Your position is not available right now.');
        }
      },
      { enableHighAccuracy: true, maximumAge: 0, timeout: 15000 },
    );
    return () => { alive = false; navigator.geolocation.clearWatch(id); };
  }, [enabled]);

  return { status, fix, message };
}
