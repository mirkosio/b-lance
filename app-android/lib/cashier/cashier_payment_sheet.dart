import 'package:flutter/material.dart';

import '../ui.dart';
import 'cashier_models.dart';
import 'cashier_service.dart';

/// Quello che l'utente ha compilato nel foglio pagamento.
class CashierPaymentDraft {
  const CashierPaymentDraft({
    required this.fromId,
    required this.toId,
    required this.amountMinor,
    required this.note,
  });

  final int fromId;
  final int toId;
  final int amountMinor;
  final String note;
}

/// Foglio "Registra pagamento": compila e valida, il salvataggio resta a chi
/// lo apre (la cassa del gruppo).
Future<CashierPaymentDraft?> showCashierPaymentSheet(
  BuildContext context, {
  required List<CashierPerson> members,
  required String currency,
  required int exponent,
}) {
  return showModalBottomSheet<CashierPaymentDraft>(
    context: context,
    isScrollControlled: true,
    backgroundColor: Colors.transparent,
    builder: (_) => _PaymentSheet(
      members: members,
      currency: currency,
      exponent: exponent,
    ),
  );
}

class _PaymentSheet extends StatefulWidget {
  const _PaymentSheet({
    required this.members,
    required this.currency,
    required this.exponent,
  });

  final List<CashierPerson> members;
  final String currency;
  final int exponent;

  @override
  State<_PaymentSheet> createState() => _PaymentSheetState();
}

class _PaymentSheetState extends State<_PaymentSheet> {
  final _amount = TextEditingController();
  final _note = TextEditingController();
  late int _fromId = widget.members.first.id;
  late int _toId = widget.members[1].id;

  @override
  void dispose() {
    _amount.dispose();
    _note.dispose();
    super.dispose();
  }

  void _submit() {
    final minor = parseCashierAmount(_amount.text, widget.exponent);
    if (_fromId == _toId) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Chi paga e chi incassa devono essere diversi'),
        ),
      );
      return;
    }
    if (minor == null || minor <= 0) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Importo non valido')),
      );
      return;
    }
    Navigator.pop(
      context,
      CashierPaymentDraft(
        fromId: _fromId,
        toId: _toId,
        amountMinor: minor,
        note: _note.text.trim(),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.only(
          left: 16,
          right: 16,
          top: 16,
          bottom: MediaQuery.of(context).viewInsets.bottom + 16,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Text(
              'Registra pagamento',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 18),
            ),
            const SizedBox(height: 6),
            Text(
              'Segna un bonifico o contanti già scambiati.',
              style: TextStyle(color: mutedOn(context), fontSize: 13),
            ),
            const SizedBox(height: 16),
            const Text(
              'Da',
              style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14),
            ),
            const SizedBox(height: 8),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final m in widget.members)
                  ChoiceChip(
                    label: Text(m.name),
                    selected: _fromId == m.id,
                    onSelected: (_) => setState(() => _fromId = m.id),
                  ),
              ],
            ),
            const SizedBox(height: 14),
            const Text(
              'A',
              style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14),
            ),
            const SizedBox(height: 8),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final m in widget.members)
                  ChoiceChip(
                    label: Text(m.name),
                    selected: _toId == m.id,
                    onSelected: (_) => setState(() => _toId = m.id),
                  ),
              ],
            ),
            const SizedBox(height: 14),
            TextField(
              controller: _amount,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: InputDecoration(
                labelText: 'Importo',
                prefixText: '${widget.currency} ',
              ),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _note,
              decoration: const InputDecoration(
                labelText: 'Nota (facoltativa)',
                hintText: 'Es. bonifico, contanti',
              ),
            ),
            const SizedBox(height: 18),
            Row(
              children: [
                Expanded(
                  child: TextButton(
                    onPressed: () => Navigator.pop(context),
                    child: const Text('Annulla'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: FilledButton(
                    onPressed: _submit,
                    child: const Text('Registra'),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
