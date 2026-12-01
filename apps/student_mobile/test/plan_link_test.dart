import 'package:campus_mithra_student/core/deep_links.dart';
import 'package:campus_mithra_student/screens/plan_screen.dart';
import 'package:flutter_test/flutter_test.dart';

// A real link made by server/planner.py share_link.
const _link = 'https://campus-mithra.vercel.app/plan#TY-xCsJADIZfJWS-wTppNynt4qBQcSkdjmtqY9u7cncVivjupojoFMj_5_vIEx-YJgp7THFChVHmoRk5BHYWtG2gcyHSIFGQqGDLoYOszEF_WwomvUBLpODu2P4dCKyq8Eqe2wUaZ-aRbAyS_AyntmVDsjpm-QX0MLi4lhSM2vcBjPZNwFpVeBZH7Gj1rABj3CwsKMlE4ciqIAJPhniKWNcKvcgx094v4Dzf2OphJaGRNz5W2OyS_RZfbw';

void main() {
  test('a kiosk plan QR opens the plan screen', () {
    final link = parseCampusUri(Uri.parse(_link), siteHost: 'campus-mithra.vercel.app');
    expect(link?.type, 'plan');
    expect(link!.appRoute, startsWith('/plan?d='));
    expect(Uri.parse(link.appRoute).queryParameters['d'], link.data);
  });

  test('the plan decodes', () {
    final plan = decodePlan(Uri.parse(_link).fragment)!;
    expect(plan.isPlan, true);
    expect(plan.title, 'Admission and hostel');
    expect(plan.steps.map((s) => s.where), ['Admission Office', 'Accounts Section']);
    expect(toBring(plan.steps), ['KCET allotment', 'marks cards', 'Fee receipt']);
    expect(plan.rules, ['Carry originals']);
  });

  test('broken plan links are rejected', () {
    expect(parseCampusUri(Uri.parse('https://campus-mithra.vercel.app/plan'), siteHost: 'campus-mithra.vercel.app'), isNull);
    expect(parseCampusUri(Uri.parse('https://campus-mithra.vercel.app/plan#a!b'), siteHost: 'campus-mithra.vercel.app'), isNull);
    expect(decodePlan('AAAAAAAAAAAA'), isNull);
  });
}
