import 'package:campus_mithra_student/core/navigation.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('a road traced with many points gives one step per stretch (same case as the website)', () {
    const map = CampusMapData(width: 400, height: 400, metersPerUnit: 1, nodes: [
      MapNode(id: 'g', x: 0, y: 200, label: 'Main Gate'),
      MapNode(id: 's1', x: 50, y: 201, label: 'Path point'),
      MapNode(id: 's2', x: 100, y: 203, label: 'Path point'),
      MapNode(id: 's3', x: 150, y: 203, label: 'Path point'),
      MapNode(id: 'l', x: 150, y: 120, label: 'Library entrance', buildingId: 'lib'),
    ], edges: [
      MapEdge(id: 'a', from: 'g', to: 's1', note: 'Main road'),
      MapEdge(id: 'b', from: 's1', to: 's2', note: 'Main road'),
      MapEdge(id: 'c', from: 's2', to: 's3', note: 'Main road'),
      MapEdge(id: 'd', from: 's3', to: 'l'),
    ]);
    final r = findRoute(map, 'g', 'l')!;
    expect(r.steps.map((s) => s.text), [
      'Start at Main Gate.',
      'Walk 150 m along the Main road.',
      'Turn left and walk 83 m to Library entrance.',
      'You have arrived at Library entrance.',
    ]);
    expect(r.nodeIds, ['g', 's1', 's2', 's3', 'l']);
  });
}
