import { adminServices } from '@/lib/server/admin';
import { HttpError, clientIp, handle, json, rateLimit } from '@/lib/server/http';

// The plan page reads a kiosk plan saved by /api/kiosk/v1/share. Public, like
// the /plan#<data> links themselves: whoever has the QR code has the plan.

export const GET = handle(async (req: Request, ctx: { params: Promise<{ id: string }> }) => {
  rateLimit(`share:${clientIp(req)}`, 60, 60_000);
  const { id } = await ctx.params;
  if (!/^[A-Za-z0-9]{6,20}$/.test(id)) throw new HttpError(404, 'This plan link is not valid.');
  const snap = await adminServices().db.doc(`kioskShares/${id}`).get();
  const d = snap.data();
  if (!d || (d.expiresAt && d.expiresAt.toMillis() < Date.now()))
    throw new HttpError(404, 'This plan has expired. Ask the kiosk again for a new one.');
  return json({ data: d.data });
});
