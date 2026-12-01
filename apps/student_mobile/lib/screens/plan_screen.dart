import 'dart:convert';
import 'dart:io' show ZLibDecoder;

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../ui/theme.dart';
import '../ui/widgets/common.dart';

// A plan or answer from the kiosk's QR code: https://<site>/plan#<data>, where
// data is raw-deflated JSON in base64url (server/planner.py share_link). The
// website's /plan page reads the same format (apps/campus_web/src/lib/plan-link.ts).

class PlanStep {
  const PlanStep(this.what, this.where, this.bring);
  final String what, where, bring;
}

class SharedPlan {
  const SharedPlan({required this.isPlan, required this.title, required this.summary, required this.steps,
      required this.rules, required this.contact, required this.answer, required this.sources});
  final bool isPlan;
  final String title, summary, contact, answer;
  final List<PlanStep> steps;
  final List<String> rules, sources;
}

String _str(Object? v, [int max = 500]) => v is String ? (v.length > max ? v.substring(0, max) : v) : '';
List<Object?> _list(Object? v) => v is List ? v : const [];

SharedPlan? decodePlan(String data) {
  if (!RegExp(r'^[A-Za-z0-9_-]{8,2000}$').hasMatch(data)) return null;
  try {
    final bytes = base64Url.decode(data + '=' * ((4 - data.length % 4) % 4));
    final o = jsonDecode(utf8.decode(ZLibDecoder(raw: true).convert(bytes)));
    if (o is! Map || o['v'] != 1 || (o['k'] != 'p' && o['k'] != 'a')) return null;
    final title = _str(o['t'], 160);
    return SharedPlan(
      isPlan: o['k'] == 'p',
      title: title.isEmpty ? 'Your campus plan' : title,
      summary: _str(o['s']),
      steps: [
        for (final s in _list(o['st']).take(12))
          PlanStep(_str(_list(s).elementAtOrNull(0), 200), _str(_list(s).elementAtOrNull(1), 100), _str(_list(s).elementAtOrNull(2), 200)),
      ].where((s) => s.what.isNotEmpty).toList(),
      rules: _list(o['r']).map((x) => _str(x, 200)).where((x) => x.isNotEmpty).take(6).toList(),
      contact: _str(o['c'], 200),
      answer: _str(o['a'], 2000),
      sources: _list(o['src']).map((x) => _str(x, 80)).where((x) => x.isNotEmpty).toList(),
    );
  } catch (_) {
    return null;
  }
}

/// Everything to carry, once each, in the order it is first needed.
List<String> toBring(List<PlanStep> steps) {
  final seen = <String, String>{};
  for (final s in steps) {
    for (final item in s.bring.split(RegExp(r',|;|\band\b')).map((x) => x.trim()).where((x) => x.isNotEmpty)) {
      seen.putIfAbsent(item.toLowerCase(), () => item);
    }
  }
  return seen.values.toList();
}

class PlanScreen extends StatefulWidget {
  const PlanScreen({super.key, required this.data});
  final String data;
  @override
  State<PlanScreen> createState() => _PlanScreenState();
}

class _PlanScreenState extends State<PlanScreen> {
  late final SharedPlan? _plan = decodePlan(widget.data);
  final _done = <int>{};

  @override
  Widget build(BuildContext context) {
    final plan = _plan;
    return Scaffold(
      appBar: AppBar(title: Text(plan == null ? 'Campus plan' : (plan.isPlan ? 'Your campus journey' : 'From the kiosk'))),
      body: plan == null
          ? const EmptyState(title: 'This link is incomplete', body: 'Scan the QR code on the Campus Mithra kiosk again, or ask the kiosk for a new plan.', icon: Icons.link_off)
          : ListView(padding: const EdgeInsets.all(16), children: plan.isPlan ? _planView(plan) : _answerView(plan)),
    );
  }

  List<Widget> _answerView(SharedPlan p) => [
        PosterText(p.title, size: 30),
        const SizedBox(height: 12),
        Card(child: Padding(padding: const EdgeInsets.all(16), child: Text(p.answer, style: const TextStyle(fontSize: 17, height: 1.45)))),
        if (p.sources.isNotEmpty)
          Padding(padding: const EdgeInsets.only(top: 8), child: Text('From: ${p.sources.join(', ')}', style: const TextStyle(fontSize: 13, color: Color(0xFF5F5446)))),
        _footer(),
      ];

  List<Widget> _planView(SharedPlan p) {
    final bring = toBring(p.steps);
    // Consecutive steps at the same place make one stop.
    final stops = <(String, List<int>)>[];
    for (var i = 0; i < p.steps.length; i++) {
      final w = p.steps[i].where;
      if (stops.isNotEmpty && w.isNotEmpty && stops.last.$1.toLowerCase() == w.toLowerCase()) {
        stops.last.$2.add(i);
      } else {
        stops.add((w, [i]));
      }
    }
    return [
      PosterText(p.title, size: 30),
      if (p.summary.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text(p.summary, style: const TextStyle(fontSize: 16))),
      const SizedBox(height: 10),
      Text('${_done.length} of ${p.steps.length} done · ${stops.length} stop${stops.length == 1 ? '' : 's'}', style: const TextStyle(fontWeight: FontWeight.w700)),
      if (bring.isNotEmpty)
        Card(
          margin: const EdgeInsets.only(top: 12),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              const Row(children: [Icon(Icons.inventory_2_outlined, size: 18), SizedBox(width: 6), Text('CARRY WITH YOU', style: TextStyle(fontWeight: FontWeight.w800, letterSpacing: 0.6))]),
              const SizedBox(height: 6),
              for (final b in bring) Text('•  $b'),
            ]),
          ),
        ),
      for (var n = 0; n < stops.length; n++)
        Card(
          margin: const EdgeInsets.only(top: 12),
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                CircleAvatar(radius: 16, backgroundColor: Brand.sun, child: Text('${n + 1}', style: const TextStyle(fontWeight: FontWeight.w800, color: Brand.ink))),
                const SizedBox(width: 10),
                const Icon(Icons.place_outlined, size: 18),
                const SizedBox(width: 4),
                Expanded(child: Text(stops[n].$1.isEmpty ? 'Next' : stops[n].$1, style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700))),
              ]),
              for (final i in stops[n].$2)
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  controlAffinity: ListTileControlAffinity.leading,
                  value: _done.contains(i),
                  onChanged: (v) => setState(() => v == true ? _done.add(i) : _done.remove(i)),
                  title: Text(p.steps[i].what,
                      style: TextStyle(decoration: _done.contains(i) ? TextDecoration.lineThrough : null, color: _done.contains(i) ? const Color(0xFF7B6E5A) : null)),
                  subtitle: p.steps[i].bring.isEmpty ? null : Text('Bring: ${p.steps[i].bring}'),
                ),
            ]),
          ),
        ),
      if (_done.length >= p.steps.length && p.steps.isNotEmpty)
        Container(
          margin: const EdgeInsets.only(top: 12),
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(color: Brand.mint, borderRadius: BorderRadius.circular(16)),
          child: const Text('All done. Have a good visit!', style: TextStyle(fontWeight: FontWeight.w700)),
        ),
      if (p.rules.isNotEmpty)
        Card(
          margin: const EdgeInsets.only(top: 12),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              const Row(children: [Icon(Icons.verified_user_outlined, size: 18), SizedBox(width: 6), Text('COLLEGE RULES TO KEEP IN MIND', style: TextStyle(fontWeight: FontWeight.w800, letterSpacing: 0.6))]),
              const SizedBox(height: 6),
              for (final r in p.rules) Text('•  $r'),
            ]),
          ),
        ),
      if (p.contact.isNotEmpty)
        Padding(padding: const EdgeInsets.only(top: 12), child: Row(children: [const Icon(Icons.phone, size: 18), const SizedBox(width: 6), Expanded(child: Text('Help: ${p.contact}'))])),
      _footer(),
    ];
  }

  Widget _footer() => Padding(
        padding: const EdgeInsets.only(top: 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          TextButton.icon(onPressed: () => context.go('/map'), icon: const Icon(Icons.map_outlined), label: const Text('Find these places on the campus map')),
          const Text("Prepared by the Campus Mithra kiosk from BIET's published information. Confirm fees and dates with the office before paying.",
              style: TextStyle(fontSize: 13, color: Color(0xFF5F5446))),
        ]),
      );
}
