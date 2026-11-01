import 'package:flutter/material.dart';

import '../../services/quotation_service.dart';

class MyQuotationsScreen extends StatefulWidget {
  const MyQuotationsScreen({super.key});

  @override
  State<MyQuotationsScreen> createState() => _MyQuotationsScreenState();
}

class _MyQuotationsScreenState extends State<MyQuotationsScreen> {
  final _service = QuotationService.instance;
  List<Map<String, dynamic>> _quotes = [];
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final quotes = await _service.listMyQuotations();
      if (!mounted) return;
      setState(() {
        _quotes = quotes;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('My Quotations')),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
              ? Center(child: Text('Error: $_error'))
              : _quotes.isEmpty
                  ? const Center(child: Text('No quotations yet.'))
                  : ListView.builder(
                      itemCount: _quotes.length,
                      itemBuilder: (context, i) {
                        final q = _quotes[i];
                        return ListTile(
                          title: Text('${q['type']} quotation'),
                          subtitle: Text('Status: ${q['status']} · v${q['quoteVersion'] ?? 1}'),
                          trailing: const Icon(Icons.chevron_right),
                          onTap: () => Navigator.of(context).pushNamed(
                            '/quotation_detail',
                            arguments: q['id'],
                          ),
                        );
                      },
                    ),
    );
  }
}
