import { randomBytes } from 'node:crypto';
import { Timestamp } from 'firebase-admin/firestore';
import { z } from 'zod';
import { adminServices } from '@/lib/server/admin';
import { handle, json, readBody } from '@/lib/server/http';
import { kioskRequest } from '@/lib/server/kiosk';

// A plan or answer too long for the kiosk's QR code: the kiosk saves it here
// and its QR holds only /plan?s=<id>. The data is the same raw-deflate base64url
// text a /plan#<data> link carries (server/planner.py share_link), so the plan
// page decodes both the same way. Kept SHARE_DAYS, then the link stops working.

const SHARE_DAYS = 30;
const Body = z.object({ data: z.string().min(8).max(8000).regex(/^[A-Za-z0-9_-]+$/, 'data must be base64url') });
const ALPHABET = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';   // no look-alikes

function newId(): string {
  return Array.from(randomBytes(10), (b) => ALPHABET[b % ALPHABET.length]).join('');
}

export const POST = handle(async (req: Request) => {
  const kiosk = await kioskRequest(req, null);
  const { data } = await readBody(req, Body);
  const id = newId();
  await adminServices().db.doc(`kioskShares/${id}`).set({
    data,
    deviceId: kiosk.deviceId,
    createdAt: Timestamp.now(),
    expiresAt: Timestamp.fromMillis(Date.now() + SHARE_DAYS * 86_400_000),
  });
  return json({ id, path: `/plan?s=${id}` }, 201);
});
