import { z } from 'zod';
import { HttpError, handle, json, readBody, requireCaller } from '@/lib/server/http';
import { FEEDBACK_CATEGORIES, createFeedback, lastFeedbackAt, listPublished, type FeedbackCategory } from '@/lib/server/feedback';

// Students' feedback about the college. GET: what students have said, with no
// names. POST: a signed-in student adds theirs; only administrators can see
// who wrote it (see lib/server/feedback.ts).

const GAP_MS = 10 * 60_000;     // one piece of feedback per student every 10 minutes
const Body = z.object({
  category: z.enum(Object.keys(FEEDBACK_CATEGORIES) as [FeedbackCategory, ...FeedbackCategory[]], { message: 'Choose what it is about.' }),
  text: z.string().trim().min(20, 'Please write at least 20 characters, so others understand the issue.').max(2000, 'Please keep it under 2000 characters.'),
});

export const GET = handle(async (req: Request) => {
  await requireCaller(req, ['student', 'staff', 'club_manager', 'admin']);
  return json({ feedback: await listPublished(), categories: FEEDBACK_CATEGORIES });
});

export const POST = handle(async (req: Request) => {
  const caller = await requireCaller(req, ['student', 'club_manager', 'admin']);
  const { category, text } = await readBody(req, Body);
  const wait = (await lastFeedbackAt(caller.uid)) + GAP_MS - Date.now();
  if (wait > 0) throw new HttpError(429, `You shared feedback a moment ago. You can add more in ${Math.ceil(wait / 60_000)} min.`);
  const id = await createFeedback(caller, category, text);
  return json({ id }, 201);
});
