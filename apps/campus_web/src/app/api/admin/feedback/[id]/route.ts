import { z } from 'zod';
import { HttpError, handle, json, readBody, requireCaller } from '@/lib/server/http';
import { deleteFeedback, setStatus } from '@/lib/server/feedback';

// Administrators: hide (or show again) feedback that looks false or abusive,
// or delete it for good - the text and the record of who wrote it.

const Body = z.object({ status: z.enum(['published', 'hidden']) });
const validId = (id: string) => { if (!/^[A-Za-z0-9]{10,40}$/.test(id)) throw new HttpError(404, 'Not found.'); };

export const PATCH = handle(async (req: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireCaller(req, ['admin']);
  const { id } = await ctx.params;
  validId(id);
  const { status } = await readBody(req, Body);
  if (!(await setStatus(id, status))) throw new HttpError(404, 'That feedback no longer exists.');
  return json({ ok: true });
});

export const DELETE = handle(async (req: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireCaller(req, ['admin']);
  const { id } = await ctx.params;
  validId(id);
  await deleteFeedback(id);
  return json({ ok: true });
});
