import 'package:cloud_functions/cloud_functions.dart';
import 'package:flutter/material.dart';

class AdminCentreScreen extends StatefulWidget {
  const AdminCentreScreen({super.key});

  @override
  State<AdminCentreScreen> createState() => _AdminCentreScreenState();
}

class _AdminCentreScreenState extends State<AdminCentreScreen> {
  final _functions = FirebaseFunctions.instance;
  bool _checking = true;
  bool _authorized = false;
  String? _error;
  List<Map<String, dynamic>> _audit = [];

  @override
  void initState() {
    super.initState();
    _verifyAccess();
  }

  Future<void> _verifyAccess() async {
    try {
      final result = await _functions.httpsCallable('adminListAuditLog').call();
      if (!mounted) return;
      setState(() {
        _authorized = true;
        _checking = false;
        _audit = (result.data['entries'] as List).cast<Map<String, dynamic>>();
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _authorized = false;
        _checking = false;
        _error = e.toString();
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_checking) {
      return const Scaffold(body: Center(child: CircularProgressIndicator()));
    }
    if (!_authorized) {
      return Scaffold(
        appBar: AppBar(title: const Text('Administration Centre')),
        body: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Text(
              'Access denied. L Nexus owner authorization is required.\n$_error',
              textAlign: TextAlign.center,
            ),
          ),
        ),
      );
    }
    return Scaffold(
      appBar: AppBar(title: const Text('L Nexus Administration Centre')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          const Text('Audit log (latest 100)', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
          const SizedBox(height: 8),
          if (_audit.isEmpty) const Text('No audit entries.'),
          for (final e in _audit)
            ListTile(
              title: Text(e['action']?.toString() ?? ''),
              subtitle: Text('Actor: ${e['actorUid']} · ${e['at']}'),
            ),
        ],
      ),
    );
  }
}
