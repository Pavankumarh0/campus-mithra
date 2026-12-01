import 'package:campus_mithra_student/core/geo.dart';
import 'package:campus_mithra_student/core/live_nav.dart';
import 'package:campus_mithra_student/core/navigation.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('the blue line starts at the walker and the walked part is split off (same case as the website)', () {
    const route = CampusRoute(nodeIds: [], edgeIds: [], distanceM: 150, minutes: 2, accessible: true, steps: []);
    const live = LiveRoute(points: [PlanPoint(0, 0), PlanPoint(100, 0), PlanPoint(100, 50)], labels: ['a', 'b', 'c'],
        cumulativeM: [0, 100, 150], maneuvers: [], route: route, destinationId: 'c');
    final s = splitRoute(live, 40);
    expect(s.ahead.map((p) => [p.x, p.y]), [[40, 0], [100, 0], [100, 50]]);
    expect(s.walked.map((p) => [p.x, p.y]), [[0, 0], [40, 0]]);
    expect(splitRoute(live, 120).ahead.map((p) => [p.x, p.y]), [[100, 20], [100, 50]]);
  });
}
