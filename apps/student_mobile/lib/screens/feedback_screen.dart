import 'dart:convert';

import 'package:firebase_auth/firebase_auth.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../app_scope.dart';
import '../core/format.dart';
import '../ui/theme.dart';
import '../ui/widgets/common.dart';
import 'member_gate.dart';

/// Student voice: report what the college gets wrong (placements, labs, hostel,
/// management...). Everyone sees the words, never the name; only college
/// administrators can see who wrote it, so false reviews can be removed. The
/// campus kiosk quotes these as "students have reported", next to the college's
/// official information. Same API as the website: /api/feedback.
class FeedbackScreen extends StatelessWidget {
  const FeedbackScreen({super.key});
  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Student voice')),
        body: MemberGate(
          why: 'Sign in with your college account to read and share student feedback.',
          path: '/feedback',
          builder: (context, me) => _FeedbackBody(canWrite: me.role != 'staff'),
        ),
      );
}

class _FeedbackBody extends StatefulWidget {
  const _FeedbackBody({required this.canWrite});
  final bool canWrite;
  @override
  State<_FeedbackBody> createState() => _FeedbackBodyState();
}

class _FeedbackBodyState extends State<_FeedbackBody> {
  List<Map<String, dynamic>>? _items;
  Map<String, String> _cats = {};
  Object? _error;
  String? _category;
  String _filter = '';
  final _text = TextEditingController();
  bool _busy = false;

  Future<Map<String, dynamic>> _call(String method, {Map<String, dynamic>? body}) async {
    final site = AppScope.of(context).config.siteUrl;
    final token = await FirebaseAuth.instance.currentUser!.getIdToken();
    final uri = Uri.parse('$site/api/feedback');
    final headers = {'Authorization': 'Bearer $token', 'Content-Type': 'application/json'};
    final res = method == 'GET' ? await http.get(uri, headers: headers) : await http.post(uri, headers: headers, body: jsonEncode(body));
    Map<String, dynamic> data;
    try {
      data = jsonDecode(res.body) as Map<String, dynamic>;
    } catch (_) {
      throw StateError('The campus service is not reachable right now.');
    }
    if (res.statusCode < 200 || res.statusCode >= 300) throw StateError(data['error']?.toString() ?? 'Request failed');
    return data;
  }

  Future<void> _load() async {
    try {
      final d = await _call('GET');
      if (!mounted) return;
      setState(() {
        _items = ((d['feedback'] as List<dynamic>?) ?? []).cast<Map<String, dynamic>>();
        _cats = ((d['categories'] as Map<String, dynamic>?) ?? {}).map((k, v) => MapEntry(k, v.toString()));
        _error = null;
      });
    } catch (e) {
      if (mounted) setState(() => _error = e);
    }
  }

  Future<void> _submit() async {
    final text = _text.text.trim();
    if (_category == null || text.length < 20) return;
    setState(() => _busy = true);
    try {
      await _call('POST', body: {'category': _category, 'text': text});
      _text.clear();
      setState(() => _category = null);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Thank you, your feedback is shared.')));
        FocusScope.of(context).unfocus();
      }
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.toString().replaceFirst('Bad state: ', ''))));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final shown = (_items ?? []).where((f) => _filter.isEmpty || f['category'] == _filter).toList();
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 32),
        children: [
          const PosterText('Report an issue or share feedback', size: 30),
          const SizedBox(height: 6),
          const Text('Placements, labs, hostel, management, anything about the college. Your name is never shown to other students or visitors.',
              style: TextStyle(color: Brand.muted)),
          const SizedBox(height: 14),
          if (widget.canWrite) _form(),
          const SizedBox(height: 18),
          Row(children: [
            const Expanded(child: PosterText('What students have reported', size: 22)),
            DropdownButton<String>(
              value: _filter,
              underline: const SizedBox.shrink(),
              items: [
                const DropdownMenuItem(value: '', child: Text('All topics')),
                for (final e in _cats.entries) DropdownMenuItem(value: e.key, child: Text(e.value)),
              ],
              onChanged: (v) => setState(() => _filter = v ?? ''),
            ),
          ]),
          const SizedBox(height: 8),
          if (_error != null)
            ErrorView(error: _error!, onRetry: _load)
          else if (_items == null)
            const Padding(padding: EdgeInsets.all(24), child: Center(child: CircularProgressIndicator()))
          else if (shown.isEmpty)
            const EmptyState(title: 'No feedback yet', body: 'Be the first to share how things really are.', icon: Icons.campaign_outlined)
          else
            for (final f in shown) _tile(f),
        ],
      ),
    );
  }

  Widget _form() => Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: Brand.paper, borderRadius: BorderRadius.circular(20), border: Border.all(color: Brand.ink, width: 2)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          const Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(Icons.verified_user_outlined, size: 18, color: Brand.ink),
            SizedBox(width: 8),
            Expanded(
              child: Text(
                'Others see only what you write. College administrators can see who wrote it, so false or abusive reviews can be removed. '
                'The campus kiosk may tell parents and students what students have reported, always marked as student feedback.',
                style: TextStyle(fontSize: 12.5, color: Brand.muted),
              ),
            ),
          ]),
          const SizedBox(height: 12),
          DropdownButtonFormField<String>(
            initialValue: _category,
            decoration: const InputDecoration(labelText: 'What is it about?'),
            items: [for (final e in _cats.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
            onChanged: (v) => setState(() => _category = v),
          ),
          const SizedBox(height: 10),
          TextField(
            controller: _text,
            minLines: 4,
            maxLines: 8,
            maxLength: 2000,
            onChanged: (_) => setState(() {}),
            decoration: const InputDecoration(
              labelText: 'Your feedback',
              hintText: 'Be specific and factual: what happened, where, when.',
              alignLabelWithHint: true,
            ),
          ),
          FilledButton(
            onPressed: _busy || _category == null || _text.text.trim().length < 20 ? null : _submit,
            child: Text(_busy ? 'Sharing...' : 'Share feedback'),
          ),
        ]),
      );

  Widget _tile(Map<String, dynamic> f) {
    final when = DateTime.tryParse(f['createdAt']?.toString() ?? '');
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(18), border: Border.all(color: Brand.ink, width: 2)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Pill(_cats[f['category']] ?? f['category'].toString(), color: Brand.bubblegum),
          const SizedBox(width: 8),
          Text('A student${when == null ? '' : ' · ${timeAgo(when)}'}', style: const TextStyle(color: Brand.muted, fontSize: 12.5)),
        ]),
        const SizedBox(height: 8),
        Text(f['text']?.toString() ?? ''),
      ]),
    );
  }
}
