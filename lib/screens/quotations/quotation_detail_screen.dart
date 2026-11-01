import 'package:flutter/material.dart';

import '../../services/quotation_service.dart';

class QuotationDetailScreen extends StatefulWidget {
  const QuotationDetailScreen({super.key, required this.quoteId});

  final String quoteId;

  @override
  State<QuotationDetailScreen> createState() => _QuotationDetailScreenState();
}

class _QuotationDetailScreenState extends State<QuotationDetailScreen> {
  final _service = QuotationService.instance;
  Map<String, dynamic>? _quote;
  bool _loading = true;
  String? _error;
  bool _acting = false;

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
      final q = await _service.getMyQuotation(widget.quoteId);
      if (!mounted) return;
      setState(() {
        _quote = q;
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

  Future<void> _accept() async {
    setState(() => _acting = true);
    try {
      await _service.acceptQuotation(widget.quoteId);
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error: $e')));
    } finally {
      if (mounted) setState(() => _acting = false);
    }
  }

  Future<void> _decline() async {
    setState(() => _acting = true);
    try {
      await _service.declineQuotation(widget.quoteId);
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error: $e')));
    } finally {
      if (mounted) setState(() => _acting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Quotation Detail')),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
              ? Center(child: Text('Error: $_error'))
              : _quote == null
                  ? const Center(child: Text('Not found.'))
                  : _buildDetail(),
    );
  }

  Widget _buildDetail() {
    final q = _quote!;
    final status = q['status'] as String? ?? '';
    final canAccept = status == 'sent';
    final approved = q['approvedTerms'] as Map<String, dynamic>?;
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Type: ${q['type']}', style: const TextStyle(fontWeight: FontWeight.bold)),
          Text('Status: $status'),
          Text('Version: ${q['quoteVersion'] ?? 1}'),
          if (q['predecessorQuoteId'] != null) Text('Predecessor: ${q['predecessorQuoteId']}'),
          if (approved != null) ...[
            const SizedBox(height: 8),
            Text('Approved price (paise): ${approved['pricePaise']}'),
          ],
          const SizedBox(height: 8),
          Text('Note: Accepting a quotation does not process payment or activate a subscription.'),
          const SizedBox(height: 16),
          if (canAccept && !_acting)
            Row(
              children: [
                ElevatedButton(onPressed: _accept, child: const Text('Accept')),
                const SizedBox(width: 12),
                OutlinedButton(onPressed: _decline, child: const Text('Decline')),
              ],
            ),
          if (_acting) const CircularProgressIndicator(),
        ],
      ),
    );
  }
}
