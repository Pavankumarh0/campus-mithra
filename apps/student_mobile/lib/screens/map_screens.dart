import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';
import 'package:go_router/go_router.dart';

import '../app_scope.dart';
import '../core/config.dart';
import '../core/constants.dart';
import '../core/geo.dart';
import '../core/live_nav.dart';
import '../core/navigation.dart';
import '../data/models.dart';
import '../data/repository.dart';
import '../ui/theme.dart';
import '../ui/widgets/campus_map_view.dart';
import '../ui/widgets/cards.dart';
import '../ui/widgets/common.dart';
import '../ui/widgets/satellite_map.dart';

/// The "From" value meaning: wherever I am now (live GPS directions).
const myLocation = '__me';

/// A place you can walk to: a building entrance or a room.
class Destination {
  const Destination(this.id, this.name, this.group, this.nodeId, this.buildingId);
  final String id, name, group, nodeId;
  final String? buildingId;
}

class CampusData {
  const CampusData(this.map, this.buildings, this.places, this.destinations);
  final CampusMapData? map;
  final List<Building> buildings;
  final List<Place> places;
  final List<Destination> destinations;
}

Future<CampusData> loadCampus(CampusRepository repo) async {
  final results = await Future.wait([repo.campusMap(), repo.buildings(), repo.places()]);
  final buildings = results[1] as List<Building>;
  final places = results[2] as List<Place>;
  return CampusData(results[0] as CampusMapData?, buildings, places, [
    for (final b in buildings)
      if (b.entranceNodeId != null) Destination(b.id, b.name, 'Buildings', b.entranceNodeId!, b.id),
    for (final p in places)
      if (p.navNodeId != null) Destination(p.id, p.room != null ? '${p.name} (${p.room})' : p.name, p.buildingName ?? 'Other places', p.navNodeId!, p.buildingId),
  ]);
}

class MapScreen extends StatelessWidget {
  const MapScreen({super.key, this.from, this.to});
  final String? from;
  final String? to;

  @override
  Widget build(BuildContext context) {
    final repo = AppScope.of(context).repo;
    return Scaffold(
        body: AsyncView<CampusData>(
          load: () => loadCampus(repo),
          builder: (context, data, _) => data.map == null
              ? const EmptyState(title: 'The campus map is not set up yet', body: 'An administrator draws it in the dashboard.', icon: Icons.map_outlined)
              : RoutePlanner(data: data, initialFrom: from, initialTo: to),
        ),
      );
  }
}

class RoutePlanner extends StatefulWidget {
  const RoutePlanner({super.key, required this.data, this.initialFrom, this.initialTo});
  final CampusData data;
  final String? initialFrom;
  final String? initialTo;
  @override
  State<RoutePlanner> createState() => _RoutePlannerState();
}

enum _Gps { off, asking, tracking, denied, disabled, error }

class _RoutePlannerState extends State<RoutePlanner> {
  // A shared route (QR or link) starts from where you are, like a phone maps app.
  late String? _from = widget.initialTo != null && widget.data.map?.geo != null && _known(widget.initialTo) != null
      ? myLocation
      : _known(widget.initialFrom);
  late String? _to = _known(widget.initialTo);
  bool _stepFree = false;
  bool _satellite = true;

  // Live directions. The position lives only in this widget's memory.
  StreamSubscription<Position>? _gpsSub;
  _Gps _gps = _Gps.off;
  Position? _fix;
  LivePlan? _plan;
  DateTime _lastPlan = DateTime.fromMillisecondsSinceEpoch(0);

  String? _known(String? id) => id == myLocation || widget.data.destinations.any((d) => d.id == id) ? id : null;

  bool get _liveWanted => _from == myLocation && widget.data.map?.geo != null && _dest(_to) != null;

  PlanFrame get _frame {
    final m = widget.data.map!;
    return PlanFrame(width: m.width, height: m.height, metersPerUnit: m.metersPerUnit, geo: m.geo!);
  }

  PlanPoint? get _here => _fix == null ? null : toPlan(_frame, LatLngPoint(_fix!.latitude, _fix!.longitude));

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _syncGps());
  }

  @override
  void dispose() {
    _gpsSub?.cancel();
    super.dispose();
  }

  /// Starts or stops the GPS to match the current choice.
  Future<void> _syncGps() async {
    if (!_liveWanted) {
      await _gpsSub?.cancel();
      _gpsSub = null;
      if (_gps != _Gps.off) setState(() { _gps = _Gps.off; _fix = null; _plan = null; });
      return;
    }
    if (_gpsSub != null) return;
    setState(() => _gps = _Gps.asking);
    try {
      if (!await Geolocator.isLocationServiceEnabled()) {
        if (mounted) setState(() => _gps = _Gps.disabled);
        return;
      }
      var perm = await Geolocator.checkPermission();
      if (perm == LocationPermission.denied) perm = await Geolocator.requestPermission();
      if (perm == LocationPermission.denied || perm == LocationPermission.deniedForever) {
        if (mounted) setState(() => _gps = _Gps.denied);
        return;
      }
      if (!mounted || !_liveWanted) return;
      // Fast first fix: the phone's last known position (only if it is from the
      // last 10 seconds - an older one is where the phone WAS: a student who
      // walked from the library to the placements office was shown at the
      // library), then a quick network fix, until the precise GPS stream below
      // gives its first reading. From then on only the GPS stream moves the dot.
      var streaming = false;
      unawaited(Geolocator.getLastKnownPosition().then((p) {
        if (p != null && mounted && _fix == null && !streaming &&
            DateTime.now().difference(p.timestamp).abs() < const Duration(seconds: 10)) {
          _onFix(p);
        }
      }).catchError((Object _) {}));
      unawaited(Geolocator.getCurrentPosition(
        locationSettings: const LocationSettings(accuracy: LocationAccuracy.medium, timeLimit: Duration(seconds: 5)),
      ).then((p) {
        if (mounted && !streaming) _onFix(p);
      }).catchError((Object _) {}));
      final settings = defaultTargetPlatform == TargetPlatform.android
          ? AndroidSettings(accuracy: LocationAccuracy.best, distanceFilter: 1, intervalDuration: const Duration(seconds: 1))
          : const LocationSettings(accuracy: LocationAccuracy.best, distanceFilter: 1);
      _gpsSub = Geolocator.getPositionStream(locationSettings: settings).listen(
        (p) {
          streaming = true;
          _onFix(p);
        },
        onError: (Object _) { if (mounted) setState(() => _gps = _Gps.error); },
      );
    } catch (_) {
      if (mounted) setState(() => _gps = _Gps.error);
    }
  }

  void _onFix(Position p) {
    if (!mounted) return;
    setState(() {
      _fix = p;
      _gps = _Gps.tracking;
      final here = _here!, to = _dest(_to);
      if (to == null) return;
      final live = _plan?.live;
      final off = live != null && progress(widget.data.map!, live, here).offRoute;
      // Plan on the first fix; re-plan when off the route (at most every 5 s).
      if ((_plan == null || _plan!.status != PlanStatus.ok || off) && DateTime.now().difference(_lastPlan).inSeconds >= 5) {
        _lastPlan = DateTime.now();
        _plan = routeFromPosition(widget.data.map!, here, to.nodeId, accessibleOnly: _stepFree);
      }
    });
  }

  void _choose(VoidCallback change) {
    setState(() {
      change();
      _plan = null;
      _lastPlan = DateTime.fromMillisecondsSinceEpoch(0);
    });
    _syncGps();
  }
  Destination? _dest(String? id) {
    for (final d in widget.data.destinations) {
      if (d.id == id) return d;
    }
    return null;
  }

  // --- full-screen navigation layout (like a phone maps app) -------------------
  bool _editing = false;
  late String? _beforeStart = _known(widget.initialFrom);

  /// Direction (degrees from north) of the route where the walker is.
  double? _bearingAlong(List<PlanPoint> pts, PlanPoint here) {
    var best = -1;
    var bestD = double.infinity;
    for (var i = 1; i < pts.length; i++) {
      final a = pts[i - 1], b = pts[i];
      final vx = b.x - a.x, vy = b.y - a.y, len2 = vx * vx + vy * vy;
      final t = len2 == 0 ? 0.0 : (((here.x - a.x) * vx + (here.y - a.y) * vy) / len2).clamp(0.0, 1.0);
      final dx = here.x - (a.x + t * vx), dy = here.y - (a.y + t * vy);
      final d = dx * dx + dy * dy;
      if (d < bestD) {
        bestD = d;
        best = i;
      }
    }
    if (best < 0) return null;
    final p = toLatLng(_frame, pts[best - 1]), q = toLatLng(_frame, pts[best]);
    const r = math.pi / 180;
    final f1 = p.lat * r, f2 = q.lat * r, dl = (q.lng - p.lng) * r;
    final y = math.sin(dl) * math.cos(f2), x = math.cos(f1) * math.sin(f2) - math.sin(f1) * math.cos(f2) * math.cos(dl);
    return (math.atan2(y, x) / r + 360) % 360;
  }
  static const _green = Color(0xFF0B7A4B);
  static const _blue = Color(0xFF1A73E8);

  static IconData _turnIcon(String text, {bool arrive = false}) {
    final t = text.toLowerCase();
    if (arrive || t.contains('arrived')) return Icons.place;
    if (t.contains('turn around')) return Icons.u_turn_left;
    if (t.contains('bear left')) return Icons.turn_slight_left;
    if (t.contains('bear right')) return Icons.turn_slight_right;
    if (t.contains('left')) return Icons.turn_left;
    if (t.contains('right')) return Icons.turn_right;
    if (t.startsWith('start')) return Icons.navigation;
    return Icons.straight;
  }

  void _start() {
    _beforeStart = _from;
    _editing = false;
    _choose(() => _from = myLocation);
  }

  void _exit() => _choose(() => _from = _beforeStart == myLocation ? null : _beforeStart);

  String _arrival(int minutes) => TimeOfDay.fromDateTime(DateTime.now().add(Duration(minutes: minutes))).format(context);

  @override
  Widget build(BuildContext context) {
    final map = widget.data.map!;
    final from = _dest(_from), to = _dest(_to);
    final navigating = _from == myLocation && map.geo != null;
    final route = from != null && to != null ? findRoute(map, from.nodeId, to.nodeId, accessibleOnly: _stepFree) : null;
    final live = _liveWanted && _plan?.status == PlanStatus.ok ? _plan!.live : null;
    final here = _liveWanted ? _here : null;
    final prog = live != null && here != null ? progress(map, live, here) : null;
    final satellite = googleMapsEnabled && map.geo != null && _satellite;
    // While walking, the blue line starts where you are and shrinks behind you.
    final split = live != null && prog != null ? splitRoute(live, prog.alongM) : null;
    final routePoints = split?.ahead ?? live?.points ?? (navigating ? null : route?.nodeIds.map((id) => PlanPoint(map.node(id)!.x, map.node(id)!.y)).toList());
    final stale = (widget.initialTo != null && to == null && _to == null) || (widget.initialFrom != null && from == null && _from == null);
    final arrived = _plan?.status == PlanStatus.arrived || (prog?.arrived ?? false);

    // Green banner while navigating.
    Widget? banner;
    if (navigating && prog != null && !arrived) {
      final m = RegExp(r'^In (\d+) m, (.*)$').firstMatch(prog.next);
      final rest = (m?.group(2) ?? prog.next).replaceFirst(RegExp(r' now$'), '');
      final words = rest.isEmpty ? rest : rest[0].toUpperCase() + rest.substring(1);
      banner = _Banner(icon: _turnIcon(rest), big: m != null ? '${m.group(1)} m' : words, small: m != null ? words : 'now');
    } else if (navigating && arrived) {
      banner = _Banner(icon: Icons.place, big: 'You have arrived', small: to?.name ?? '');
    }

    String? status;
    if (navigating) {
      status = switch (_gps) {
        _Gps.asking => 'Finding your location... allow location access if asked.',
        _Gps.denied => 'Location access is off for Campus Mithra. Allow it in your phone settings, or exit and follow the route overview.',
        _Gps.disabled => 'Location is switched off on this phone. Turn it on to get live directions.',
        _Gps.error => 'Your position is not available right now. Step outside or try again.',
        _ => _plan == null && _gps == _Gps.tracking
            ? 'Getting directions...'
            : _plan?.status == PlanStatus.offCampus
                ? 'You are about ${_plan!.distanceM} m from the nearest campus path. Directions start once you are on campus.'
                : _plan?.status == PlanStatus.noRoute
                    ? 'There is no mapped path from here to ${to?.name ?? 'there'} yet.'
                    : null,
      };
    }
    final accuracy = navigating ? _fix?.accuracy.round() : null;
    final minutes = navigating ? prog?.minutes : route?.minutes;
    final meters = navigating ? prog?.remainingM : route?.distanceM;
    final steps = navigating ? (live?.route.steps ?? const <RouteStep>[]) : (route?.steps ?? const <RouteStep>[]);

    final mapView = satellite
        ? SatelliteCampusMap(
            map: map,
            buildings: widget.data.buildings,
            routePoints: routePoints,
            walkedPoints: split?.walked,
            startNodeId: navigating ? null : from?.nodeId,
            endNodeId: to?.nodeId,
            highlightBuildingId: to?.buildingId,
            showMyLocation: _gps == _Gps.tracking,
            follow: live != null && _fix != null ? LatLngPoint(_fix!.latitude, _fix!.longitude) : null,
            bearing: live != null && here != null ? _bearingAlong(live.points, here) : null,
            onBuildingTap: navigating ? null : (b) => _choose(() => _to = _known(b.id)),
            nav: true,
          )
        : Container(
            color: const Color(0xFFF3EDE2),
            padding: const EdgeInsets.fromLTRB(6, 120, 6, 210),
            child: CampusMapView(
              map: map,
              buildings: widget.data.buildings,
              route: live == null && !navigating ? route : null,
              startNodeId: navigating ? null : from?.nodeId,
              endNodeId: to?.nodeId,
              highlightBuildingId: to?.buildingId,
              onBuildingTap: navigating ? null : (b) => _choose(() => _to = _known(b.id)),
              me: here,
              livePath: split?.ahead ?? live?.points,
            ),
          );

    final topCard = Material(
      color: Colors.white,
      elevation: 6,
      borderRadius: BorderRadius.circular(18),
      child: InkWell(
        borderRadius: BorderRadius.circular(18),
        onTap: () => setState(() => _editing = true),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 12, 6, 12),
          child: Row(children: [
            const Column(mainAxisSize: MainAxisSize.min, children: [
              Icon(Icons.radio_button_unchecked, size: 14, color: Color(0xFF64748B)),
              SizedBox(height: 8),
              Icon(Icons.place, size: 16, color: Color(0xFFD93025)),
            ]),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(from?.name ?? 'Choose a start', maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Color(0xFF475569))),
                const SizedBox(height: 6),
                Text(to?.name ?? 'Choose a destination', maxLines: 1, overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16)),
              ]),
            ),
            IconButton(tooltip: 'Search places', icon: const Icon(Icons.search), onPressed: () => context.push('/directory')),
          ]),
        ),
      ),
    );

    final layers = googleMapsEnabled && map.geo != null
        ? Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Align(
              alignment: Alignment.centerRight,
              child: FloatingActionButton.small(
                heroTag: 'layers',
                backgroundColor: Colors.white,
                foregroundColor: const Color(0xFF334155),
                tooltip: _satellite ? 'Show the campus plan' : 'Show satellite',
                onPressed: () => setState(() => _satellite = !_satellite),
                child: Icon(_satellite ? Icons.map_outlined : Icons.satellite_alt),
              ),
            ),
          )
        : const SizedBox.shrink();

    Widget left;
    if (arrived) {
      left = const Text('You are here', style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: _green));
    } else if (minutes != null && meters != null) {
      left = Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text.rich(TextSpan(children: [
          TextSpan(text: '$minutes min ', style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: _green)),
          TextSpan(text: '($meters m)', style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: Color(0xFF64748B))),
        ])),
        Text('${navigating ? 'Arrive ${_arrival(minutes)}' : 'Walking'}${to != null ? ' · ${to.name}' : ''}',
            maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Color(0xFF475569))),
      ]);
    } else {
      left = Text(
        to == null
            ? 'Choose where you want to go.'
            : from != null && route == null && !navigating
                ? (_stepFree ? 'No step-free route is mapped here. Turn off step-free.' : 'These places are not connected on the campus map yet.')
                : navigating
                    ? 'Getting directions...'
                    : 'Choose a starting place.',
        style: const TextStyle(fontWeight: FontWeight.w600),
      );
    }
    final summary = Row(children: [
      Expanded(child: left),
      const SizedBox(width: 10),
      if (navigating)
        FilledButton.icon(
          style: FilledButton.styleFrom(backgroundColor: const Color(0xFFD93025), padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14)),
          onPressed: _exit,
          icon: const Icon(Icons.close),
          label: const Text('Exit', style: TextStyle(fontWeight: FontWeight.w700)),
        )
      else if (map.geo != null && to != null)
        FilledButton.icon(
          style: FilledButton.styleFrom(backgroundColor: _blue, padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 14)),
          onPressed: _start,
          icon: const Icon(Icons.navigation),
          label: const Text('Start', style: TextStyle(fontWeight: FontWeight.w700)),
        ),
    ]);

    final sheetChildren = <Widget>[
      Center(
        child: Container(width: 40, height: 5, margin: const EdgeInsets.only(bottom: 12),
            decoration: BoxDecoration(color: const Color(0xFFCBD5E1), borderRadius: BorderRadius.circular(3))),
      ),
      if (stale)
        const Padding(
          padding: EdgeInsets.only(bottom: 10),
          child: Text('That link points to a place that is no longer on the campus map. Choose a destination.', style: TextStyle(color: Color(0xFFB45309))),
        ),
      if (_editing && !navigating) ...[
        _picker('From', _from, (v) => _choose(() => _from = v)),
        Align(
          child: IconButton(
            tooltip: 'Swap start and destination',
            icon: const Icon(Icons.swap_vert),
            onPressed: () => _choose(() {
              final t = _from;
              _from = _to;
              _to = t;
            }),
          ),
        ),
        _picker('To', _to, (v) => _choose(() => _to = v)),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Step-free route only'),
          secondary: const Icon(Icons.accessible),
          value: _stepFree,
          onChanged: (v) => _choose(() => _stepFree = v),
        ),
        FilledButton(style: FilledButton.styleFrom(backgroundColor: _blue), onPressed: () => setState(() => _editing = false), child: const Text('Done')),
      ] else ...[
        summary,
        if (status != null)
          Container(
            margin: const EdgeInsets.only(top: 12),
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: const Color(0xFFFFFBEB), borderRadius: BorderRadius.circular(12)),
            child: Text(status, style: const TextStyle(color: Color(0xFF78350F))),
          ),
        if (accuracy != null && accuracy > 35)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text('Weak GPS signal (within $accuracy m). Step outside or wait a moment.',
                style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: Color(0xFFB45309))),
          ),
        if (prog?.offRoute ?? false)
          const Padding(padding: EdgeInsets.only(top: 8), child: Text('Re-routing...', style: TextStyle(fontWeight: FontWeight.w600, color: Color(0xFFB45309)))),
        if (!navigating && map.geo == null && to != null)
          const Padding(
            padding: EdgeInsets.only(top: 8),
            child: Text('Live GPS directions start once the campus map is placed on Google Maps. Follow the steps below.',
                style: TextStyle(fontSize: 12, color: Color(0xFF64748B))),
          ),
        if (steps.isNotEmpty) ...[
          const SizedBox(height: 14),
          Text('Steps (${steps.length})', style: const TextStyle(fontWeight: FontWeight.w700)),
          for (var i = 0; i < steps.length; i++)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 8),
              child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Icon(_turnIcon(steps[i].text, arrive: i == steps.length - 1), size: 22, color: const Color(0xFF334155)),
                const SizedBox(width: 12),
                Expanded(child: Text(steps[i].text)),
                if (steps[i].distanceM > 0) Text('${steps[i].distanceM} m', style: const TextStyle(fontSize: 12, color: Color(0xFF64748B))),
              ]),
            ),
        ],
        if (navigating)
          const Padding(
            padding: EdgeInsets.only(top: 12),
            child: Text('Your location stays on this phone. Campus Mithra does not store it.',
                textAlign: TextAlign.center, style: TextStyle(fontSize: 12, color: Color(0xFF64748B))),
          ),
      ],
    ];

    return Stack(children: [
      Positioned.fill(child: mapView),
      Positioned(
        top: 0,
        left: 0,
        right: 0,
        child: SafeArea(
          bottom: false,
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              if (banner != null) Semantics(liveRegion: true, child: banner) else if (!navigating) topCard,
              layers,
            ]),
          ),
        ),
      ),
      DraggableScrollableSheet(
        key: ValueKey(_editing),
        initialChildSize: _editing ? 0.6 : 0.26,
        minChildSize: 0.14,
        maxChildSize: 0.88,
        builder: (context, scroll) => Material(
          color: Colors.white,
          elevation: 16,
          borderRadius: const BorderRadius.vertical(top: Radius.circular(24)),
          child: ListView(controller: scroll, padding: const EdgeInsets.fromLTRB(20, 8, 20, 24), children: sheetChildren),
        ),
      ),
    ]);
  }

  Widget _picker(String label, String? value, ValueChanged<String?> onChanged, {bool live = false}) => DropdownButtonFormField<String>(
        key: ValueKey('$label-$value'),
        initialValue: value,
        isExpanded: true,
        decoration: InputDecoration(labelText: label),
        items: [
          if (live) const DropdownMenuItem(value: myLocation, child: Text('My location (live directions)')),
          for (final d in widget.data.destinations)
            DropdownMenuItem(value: d.id, child: Text(d.group == 'Buildings' ? d.name : '${d.name} · ${d.group}', overflow: TextOverflow.ellipsis)),
        ],
        onChanged: onChanged,
      );
}

/// Search the campus directory.
class DirectoryScreen extends StatefulWidget {
  const DirectoryScreen({super.key});
  @override
  State<DirectoryScreen> createState() => _DirectoryScreenState();
}

class _DirectoryScreenState extends State<DirectoryScreen> {
  String _q = '';

  static int score(Place p, String query) {
    final q = query.toLowerCase().replaceAll(RegExp('[^a-z0-9 ]'), ' ').trim();
    if (q.isEmpty) return 1;
    final fields = [p.name, p.room ?? '', p.type, p.buildingName ?? '', ...p.keywords].map((f) => f.toLowerCase()).toList();
    final compact = q.replaceAll(' ', '');
    var s = p.name.toLowerCase().startsWith(q) ? 50 : 0;
    if (fields.any((f) => f.replaceAll(RegExp('[^a-z0-9]'), '') == compact)) s += 40;
    for (final word in q.split(' ')) {
      if (!fields.any((f) => f.contains(word))) return 0;
      s += 5;
    }
    return s;
  }

  @override
  Widget build(BuildContext context) {
    final repo = AppScope.of(context).repo;
    return Scaffold(
        appBar: AppBar(title: const Text('Find a place')),
        body: AsyncView<List<Place>>(
          load: () => repo.places(),
          builder: (context, places, _) {
            final results = places.map((p) => (p, score(p, _q))).where((x) => x.$2 > 0).toList()..sort((a, b) => b.$2.compareTo(a.$2));
            return ListView(children: [
              Padding(
                padding: const EdgeInsets.all(16),
                child: TextField(
                  autofocus: true,
                  decoration: const InputDecoration(prefixIcon: Icon(Icons.search), hintText: 'Library, B-104, exam section, gym...'),
                  onChanged: (v) => setState(() => _q = v),
                ),
              ),
              if (results.isEmpty)
                EmptyState(title: 'Nothing matches', body: 'No room or facility matches "$_q". Try a shorter word.')
              else
                for (final (p, _) in results) PlaceTile(p),
            ]);
          },
        ),
      );
  }
}

class PlaceScreen extends StatelessWidget {
  const PlaceScreen({super.key, required this.id});
  final String id;
  @override
  Widget build(BuildContext context) {
    final repo = AppScope.of(context).repo;
    return Scaffold(
        appBar: AppBar(),
        body: AsyncView<(Place?, CampusData)>(
          load: () async => (await repo.place(id), await loadCampus(repo)),
          builder: (context, data, _) {
            final (place, campus) = data;
            if (place == null) return const UnknownDestination(what: 'place');
            return ListView(padding: const EdgeInsets.all(16), children: [
              Wrap(spacing: 6, children: [Pill(C.label(C.locationTypeLabels, place.type), color: Brand.tealDark), SampleBadge(show: place.isSample)]),
              const SizedBox(height: 8),
              PosterText(place.name, size: 46, stop: false),
              if (place.where.isNotEmpty) Text(place.where, style: const TextStyle(color: Color(0xFF5F5446))),
              if (place.openingHours != null) ...[const SizedBox(height: 8), Row(children: [const Icon(Icons.schedule, size: 18), const SizedBox(width: 6), Text(place.openingHours!)])],
              if (place.description != null) ...[const SizedBox(height: 12), Text(place.description!)],
              const SizedBox(height: 16),
              FilledButton.icon(onPressed: () => context.go('/map?to=${place.id}'), icon: const Icon(Icons.directions_walk), label: const Text('Get directions')),
              if (place.buildingId != null)
                TextButton(onPressed: () => context.push('/building/${place.buildingId}'), child: Text('About ${place.buildingName ?? 'the building'}')),
              if (campus.map != null) ...[
                const SizedBox(height: 12),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(6),
                    child: CampusMapView(map: campus.map!, buildings: campus.buildings, highlightBuildingId: place.buildingId, endNodeId: place.navNodeId),
                  ),
                ),
              ],
            ]);
          },
        ),
      );
  }
}

class BuildingScreen extends StatelessWidget {
  const BuildingScreen({super.key, required this.id});
  final String id;
  @override
  Widget build(BuildContext context) {
    final repo = AppScope.of(context).repo;
    return Scaffold(
        appBar: AppBar(),
        body: AsyncView<(Building?, List<Place>)>(
          load: () async {
            final b = await repo.building(id);
            return (b, b == null ? <Place>[] : await repo.placesIn(id));
          },
          builder: (context, data, _) {
            final (b, places) = data;
            if (b == null) return const UnknownDestination(what: 'building');
            return ListView(children: [
              Padding(
                padding: const EdgeInsets.all(16),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Wrap(spacing: 6, children: [Pill(b.code), SampleBadge(show: b.isSample)]),
                  const SizedBox(height: 8),
                  PosterText(b.name, size: 46, stop: false),
                  if (b.openingHours != null) Padding(padding: const EdgeInsets.only(top: 6), child: Text(b.openingHours!)),
                  if (b.accessible) const Padding(padding: EdgeInsets.only(top: 6), child: Row(children: [Icon(Icons.accessible, size: 18), SizedBox(width: 6), Text('Step-free entrance')])),
                  if (b.description != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(b.description!)),
                  const SizedBox(height: 16),
                  FilledButton.icon(onPressed: () => context.go('/map?to=${b.id}'), icon: const Icon(Icons.directions_walk), label: const Text('Get directions')),
                ]),
              ),
              const SectionHeader('Inside this building', icon: Icons.meeting_room_outlined),
              if (places.isEmpty) const EmptyState(title: 'No rooms listed yet') else for (final p in places) PlaceTile(p),
            ]);
          },
        ),
      );
  }
}

/// Safe screen for unknown, removed or malformed QR destinations.
class UnknownDestination extends StatelessWidget {
  const UnknownDestination({super.key, this.what = 'place'});
  final String what;
  @override
  Widget build(BuildContext context) => EmptyState(
        icon: Icons.search_off,
        title: 'We could not find that $what',
        body: 'The QR code or link may be out of date, or the $what is no longer listed.',
        action: FilledButton(onPressed: () => context.go('/'), child: const Text('Go home')),
      );
}

/// Green instruction banner at the top while navigating.
class _Banner extends StatelessWidget {
  const _Banner({required this.icon, required this.big, required this.small});
  final IconData icon;
  final String big, small;
  @override
  Widget build(BuildContext context) => Material(
        color: const Color(0xFF0B7A4B),
        elevation: 6,
        borderRadius: BorderRadius.circular(18),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Row(children: [
            Icon(icon, size: 48, color: Colors.white),
            const SizedBox(width: 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                Text(big, style: const TextStyle(color: Colors.white, fontSize: 28, fontWeight: FontWeight.w800, height: 1.1)),
                if (small.isNotEmpty)
                  Text(small, maxLines: 2, overflow: TextOverflow.ellipsis,
                      style: const TextStyle(color: Color(0xE6FFFFFF), fontSize: 16, fontWeight: FontWeight.w600)),
              ]),
            ),
          ]),
        ),
      );
}
