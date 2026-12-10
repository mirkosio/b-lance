import 'package:blance/export_csv.dart';
import 'package:blance/models.dart';
import 'package:flutter_test/flutter_test.dart';

GroupDetail _detail() => const GroupDetail(
  id: 1,
  name: '=Weird; group',
  baseCurrency: 'EUR',
  inviteCode: 'ABC123',
  members: [
    Member(
      userId: 1,
      name: 'Marco',
      color: '#5F8D6E',
      netMinor: 123456,
      role: 'owner',
      active: true,
      isMe: true,
      perms: [],
    ),
  ],
  transfers: [],
  expenses: [
    Expense(
      id: 1,
      description: '@SUM(A1:A9)',
      category: 'food',
      amountMinor: 1000,
      currency: 'EUR',
      baseAmountMinor: 1000,
      baseCurrency: 'EUR',
      paidBy: 1,
      createdBy: 1,
      payerName: 'Luca',
      createdAt: '2026-01-02T10:00:00Z',
      splitMethod: 'even',
      shares: [Share(userId: 1, amountMinor: 1000)],
      voided: false,
    ),
  ],
  payments: [
    Payment(
      id: 1,
      fromUser: 1,
      fromName: 'Marco',
      toUser: 2,
      toName: 'Luca',
      amountMinor: 500,
      currency: 'EUR',
      note: '=nota',
      voided: false,
      createdAt: '2026-01-03T09:30:00Z',
    ),
  ],
  totalExpensesMinor: 1000,
  isOwner: true,
  perms: [],
);

void main() {
  test('il CSV ha le stesse colonne e lo stesso formato del server', () {
    final csv = buildGroupCsv(_detail(), now: DateTime(2026, 12, 10, 11, 30));
    final lines = csv.split('\n');
    expect(lines.first, startsWith('B-Lance;"\'=Weird'));
    expect(csv, contains('Generato;10/12/2026 11:30'));
    expect(csv, contains('Marco;1234,56;EUR'));
    expect(csv, contains('Data;Descrizione;Categoria;Stato;Pagato da;Importo;Valuta;Importo base;Quote'));
    expect(csv, contains('02/01/2026'));
    expect(csv, contains('Marco: 10,00'));
    expect(csv, contains('03/01/2026'));
  });

  test('le formule sono neutralizzate anche nelle colonne di testo', () {
    final csv = buildGroupCsv(_detail());
    expect(csv, contains("'@SUM(A1:A9)"));
    expect(csv, contains("'=nota"));
    expect(csv, isNot(contains(';@SUM')));
  });

  test('gli importi negativi restano numeri, non apostrofi', () {
    final detail = GroupDetail(
      id: 1,
      name: 'Gruppo',
      baseCurrency: 'EUR',
      inviteCode: 'ABC',
      members: const [
        Member(
          userId: 1,
          name: 'Marco',
          color: '#5F8D6E',
          netMinor: -1250,
          role: 'owner',
          active: true,
          isMe: true,
          perms: [],
        ),
      ],
      transfers: const [],
      expenses: const [],
      payments: const [],
      totalExpensesMinor: 0,
      isOwner: true,
      perms: const [],
    );
    final csv = buildGroupCsv(detail);
    expect(csv, contains('Marco;-12,50;EUR'));
    expect(csv, isNot(contains("'-12,50")));
  });
}
