import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import '../models/fee_model.dart';
import '../services/firestore_service.dart';
import '../widgets/app_palette.dart';
import '../widgets/windows_desktop_ui.dart';
import 'windows_desktop_shell.dart';
import '../templates/animations/screen_transitions.dart';
import 'windows_record_payment_screen.dart';

class WindowsFeeDetailScreen extends StatefulWidget {
  const WindowsFeeDetailScreen({super.key, required this.fee});

  final FeeModel fee;

  @override
  State<WindowsFeeDetailScreen> createState() => _WindowsFeeDetailScreenState();
}

class _WindowsFeeDetailScreenState extends State<WindowsFeeDetailScreen> {
  final _service = FirestoreService();
  final _money = NumberFormat('#,##0.00', 'en_US');
  final _dateFmt = DateFormat('dd MMM yyyy');

  List<FeeTransaction> _transactions = const [];
  bool _loadingTx = true;
  String? _txError;

  late FeeModel _fee = widget.fee;

  @override
  void initState() {
    super.initState();
    _loadTransactions();
  }

  Future<void> _refreshFee() async {
    try {
      final fees = await _service.watchFees().first;
      if (!mounted) {
        return;
      }
      FeeModel? updated;
      for (final item in fees) {
        if (item.id == widget.fee.id) {
          updated = item;
          break;
        }
      }
      if (updated == null) {
        return;
      }
      final refreshed = updated;
      setState(() {
        _fee = refreshed;
      });
    } catch (_) {
    }
  }

  Future<void> _loadTransactions() async {
    try {
      final tx = await _service.fetchFeeTransactions(widget.fee.id);
      if (!mounted) {
        return;
      }
      setState(() {
        _transactions = tx;
        _loadingTx = false;
        _txError = null;
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _loadingTx = false;
        _txError = 'Could not load the payment history.';
      });
    }
  }

  Future<void> _openRecordPayment() async {
    final recorded = await Navigator.of(context).push<bool>(
      TemplatePageRoute<bool>(
        builder: (_) => WindowsDesktopShell(
          activeRoute: '/fee',
          child: WindowsRecordPaymentScreen(fee: _fee),
        ),
      ),
    );
    if (recorded == true && mounted) {
      await _loadTransactions();
      await _refreshFee();
    }
  }

  Future<void> _deleteFee() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: Colors.white,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: const Text(
          'Delete this fee record?',
          style: TextStyle(
            color: AppPalette.textPrimary,
            fontSize: 16,
            fontWeight: FontWeight.w800,
          ),
        ),
        content: Text(
          'The record for ${widget.fee.clientName} and all of its recorded '
          'payments will be removed. This cannot be undone.',
          style: const TextStyle(
            color: AppPalette.textMuted,
            fontSize: 13,
            height: 1.5,
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            style: WindowsButtonStyles.ghost(),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(ctx).pop(true),
            style: WindowsButtonStyles.danger(),
            child: const Text('Delete record'),
          ),
        ],
      ),
    );
    if (confirmed != true) {
      return;
    }
    await _service.deleteFee(widget.fee.id);
    if (!mounted) {
      return;
    }
    Navigator.of(context).pop();
  }
  @override
  Widget build(BuildContext context) {
    final fee = _fee;
    final settled = fee.status == FeeStatus.settled;

    return Scaffold(
      backgroundColor: AppPalette.canvas,
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(30, 25, 30, 28),
          child: SingleChildScrollView(
            child: Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 1000),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    _header(settled),
                    const SizedBox(height: 20),
                    _balances(fee),
                    const SizedBox(height: 16),
                    _services(fee),
                    if (fee.notes != null && fee.notes!.isNotEmpty) ...[
                      const SizedBox(height: 16),
                      _notes(fee.notes!),
                    ],
                    const SizedBox(height: 16),
                    _ledger(),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _header(bool settled) {
    final fee = _fee;
    return WindowsPageHeader(
      eyebrow: 'PRACTICE FINANCES',
      title: fee.clientName,
      subtitle: fee.caseTitle,
      leading: IconButton(
        onPressed: () => Navigator.of(context).pop(),
        icon: const Icon(Icons.arrow_back_rounded),
        tooltip: 'Back to fees',
      ),
      actions: Wrap(
        spacing: 8,
        runSpacing: 8,
        alignment: WrapAlignment.end,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          if (!settled)
            FilledButton.icon(
              onPressed: _openRecordPayment,
              icon: const Icon(Icons.payments_rounded, size: 18),
              label: const Text('Record payment'),
              style: WindowsButtonStyles.primary(),
            ),
          IconButton(
            onPressed: _deleteFee,
            icon: const Icon(Icons.delete_outline_rounded),
            color: AppPalette.statusDanger,
            tooltip: 'Delete record',
          ),
        ],
      ),
    );
  }

  Widget _balances(FeeModel fee) {
    final tiles = <Widget>[
      _balanceTile('AGREED', fee.agreedTotal, AppPalette.textPrimary),
      _balanceTile('COLLECTED', fee.collectedTotal, AppPalette.statusSuccess),
      _balanceTile(
        'OUTSTANDING',
        fee.pendingTotal,
        fee.pendingTotal > 0
            ? AppPalette.statusDanger
            : AppPalette.statusSuccess,
      ),
      _statusTile(fee),
    ];

    return LayoutBuilder(
      builder: (context, constraints) {
        if (constraints.maxWidth < 820) {
          final tileWidth = (constraints.maxWidth - 12) / 2;
          return Wrap(
            spacing: 12,
            runSpacing: 12,
            children: [
              for (final tile in tiles)
                SizedBox(width: tileWidth, child: tile),
            ],
          );
        }
        return Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (var i = 0; i < 3; i++) ...[
              Expanded(child: tiles[i]),
              const SizedBox(width: 12),
            ],
            Expanded(flex: 2, child: tiles[3]),
          ],
        );
      },
    );
  }

  Widget _statusTile(FeeModel fee) {
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppPalette.borderLight),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'STATUS',
            style: TextStyle(
              color: AppPalette.textMuted,
              fontSize: 10,
              fontWeight: FontWeight.w800,
              letterSpacing: 1,
            ),
          ),
          const SizedBox(height: 9),
          Row(
            children: [
              Container(
                width: 9,
                height: 9,
                decoration: BoxDecoration(
                  color: fee.status == FeeStatus.settled
                      ? AppPalette.statusSuccess
                      : AppPalette.statusWarning,
                  shape: BoxShape.circle,
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  fee.status.label,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: AppPalette.textPrimary,
                    fontSize: 14,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _balanceTile(String label, double amount, Color color) {
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppPalette.borderLight),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: const TextStyle(
              color: AppPalette.textMuted,
              fontSize: 10,
              fontWeight: FontWeight.w800,
              letterSpacing: 1,
            ),
          ),
          const SizedBox(height: 9),
          Text(
            '? ${_money.format(amount)}',
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
              color: color,
              fontSize: 21,
              fontWeight: FontWeight.w800,
            ),
          ),
        ],
      ),
    );
  }

  Widget _services(FeeModel fee) {
    return WindowsPanel(
      title: 'Services',
      child: fee.services.isEmpty
          ? const Text(
              'No service line items were recorded for this fee.',
              style: TextStyle(color: AppPalette.textMuted, fontSize: 12),
            )
          : Column(
              children: [
                for (final service in fee.services)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 9),
                    child: Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                service.serviceName,
                                style: const TextStyle(
                                  color: AppPalette.textPrimary,
                                  fontWeight: FontWeight.w700,
                                  fontSize: 13,
                                ),
                              ),
                              const SizedBox(height: 2),
                              Text(
                                '? ${_money.format(service.rate)} � ${service.quantity}',
                                style: const TextStyle(
                                  color: AppPalette.textMuted,
                                  fontSize: 11,
                                ),
                              ),
                            ],
                          ),
                        ),
                        Text(
                          '? ${_money.format(service.subtotal)}',
                          style: const TextStyle(
                            color: AppPalette.textPrimary,
                            fontWeight: FontWeight.w800,
                            fontSize: 13,
                          ),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
    );
  }

  Widget _notes(String notes) {
    return WindowsPanel(
      title: 'Notes',
      child: Text(
        notes,
        style: const TextStyle(
          color: AppPalette.textMuted,
          fontSize: 13,
          height: 1.5,
        ),
      ),
    );
  }

  Widget _ledger() {
    return WindowsPanel(
      title: 'Payment history',
      child: _loadingTx
          ? const Padding(
              padding: EdgeInsets.symmetric(vertical: 18),
              child: Center(
                child: SizedBox(
                  height: 22,
                  width: 22,
                  child: CircularProgressIndicator(
                    strokeWidth: 2.4,
                    color: AppPalette.primaryGreen,
                  ),
                ),
              ),
            )
          : _txError != null
          ? WindowsMessageState(
              icon: Icons.error_outline_rounded,
              title: 'Could not load payment history',
              message: _txError!,
              isError: true,
            )
          : _transactions.isEmpty
          ? WindowsMessageState(
              icon: Icons.receipt_long_outlined,
              title: 'No payments recorded',
              message:
                  'No payments have been recorded against this fee yet.',
            )
          : Column(
              children: [
                for (final tx in _transactions)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 9),
                    child: Row(
                      children: [
                        Container(
                          width: 36,
                          height: 36,
                          decoration: BoxDecoration(
                            color: AppPalette.statusTile,
                            borderRadius: BorderRadius.circular(10),
                          ),
                          child: const Icon(
                            Icons.payments_rounded,
                            color: AppPalette.primaryGreen,
                            size: 18,
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                tx.receiptNumber == null ||
                                        tx.receiptNumber!.isEmpty
                                    ? tx.paymentMode
                                    : '${tx.paymentMode} � ${tx.receiptNumber}',
                                style: const TextStyle(
                                  color: AppPalette.textPrimary,
                                  fontWeight: FontWeight.w700,
                                  fontSize: 13,
                                ),
                              ),
                              const SizedBox(height: 2),
                              Text(
                                _dateFmt.format(tx.paymentDate),
                                style: const TextStyle(
                                  color: AppPalette.textMuted,
                                  fontSize: 11,
                                ),
                              ),
                            ],
                          ),
                        ),
                        Text(
                          '? ${_money.format(tx.amount)}',
                          style: const TextStyle(
                            color: AppPalette.primaryGreen,
                            fontWeight: FontWeight.w800,
                            fontSize: 14,
                          ),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
    );
  }
}
