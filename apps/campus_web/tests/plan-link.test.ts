import { describe, expect, it } from 'vitest';
import { decodePlan, stops, toBring } from '@/lib/plan-link';

// Links made by server/planner.py share_link.
const PLAN = '#dZDBasNADER_RehsAr3m1KbtMVDa0EvIQdmVbRF710hKiin998qG0kt7WtjRm2HmE2-4vWvwglucsEGP9yGPYia1AJUMfTXnISQL6dArM5jXyTbw5qQO5OA9wwIVMVfyhdwNNV02CxWOxyO-s0o7Q67pOnJxC-UvIr73pBfrmd0aCK1YywqJ1aWVRM54ao74QvOa2jL_7_TE41IgK7W-UvtwXbEP0swlTnZ1tt-Gj88HkBBcfIYUN-sAkQHKiWUKl1ODGoXwlbpOSgdi4NVpGGaYtPZyFuccYZhiLfoZ0u7Pwp5v3YbzFb--AQ';
const ANSWER = '#q1YqU7Iy1FHKVrJSSlTSUSoB0uEZqUWpCpnFCiUZqQo5mUlFiUWV9kC5RKBcCEIIpCIzD6zIMSU3My-zuKQosSQzP0_BKSc_OVtPwTsxLy8xJVHhwabpDzb3Pti04cGmpgeblj7YtO_Bpk0PNq0HGllclKxkFa1kaBIPNVQvN0UpthYA';

describe('kiosk plan links', () => {
  it('reads a plan and groups stops', async () => {
    const p = (await decodePlan(PLAN))!;
    expect(p.kind).toBe('plan');
    expect(p.steps).toHaveLength(3);
    expect(stops(p.steps).map((s) => [s.where, s.steps.length])).toEqual([['Administration Block', 2], ['Boys hostel', 1]]);
    expect(toBring(p.steps)).toEqual(['Marksheets', 'transfer certificate', 'Demand draft', 'CET identity card', 'fee receipt']);
  });
  it('reads an answer with Kannada', async () => {
    const a = (await decodePlan(ANSWER))!;
    expect(a.kind).toBe('answer');
    expect(a.answer).toContain('ಗ್ರಂಥಾಲಯ');
  });
  it('rejects broken links', async () => {
    expect(await decodePlan('#nope!')).toBeNull();
    expect(await decodePlan('#' + PLAN.slice(1, 30))).toBeNull();
    expect(await decodePlan('')).toBeNull();
  });
});
