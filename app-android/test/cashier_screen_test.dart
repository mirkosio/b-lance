import 'dart:convert';

import 'package:blance/cashier/cashier_models.dart';
import 'package:blance/cashier/cashier_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

CashierGroup _group() => CashierGroup(
  id: 1,
  name: 'Vacanza',
  members: [
    CashierPerson(id: 1, name: 'Marco'),
    CashierPerson(id: 2, name: 'Luca'),
  ],
);

Future<void> _pumpPhone(WidgetTester tester, Widget child) async {
  tester.view.physicalSize = const Size(1080, 2400);
  tester.view.devicePixelRatio = 3;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(MaterialApp(home: child));
  await tester.pumpAndSettle();
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets('la cassa del gruppo si apre e mostra persone e azioni', (
    tester,
  ) async {
    await _pumpPhone(tester, CashierGroupScreen(group: _group()));

    expect(find.text('Vacanza'), findsWidgets);
    expect(find.text('Spesa'), findsWidgets);
  });

  testWidgets('il foglio spesa si apre dalla cassa', (tester) async {
    await _pumpPhone(tester, CashierGroupScreen(group: _group()));

    await tester.tap(find.text('Spesa').first);
    await tester.pumpAndSettle();

    expect(find.text('Descrizione (es. Cena)'), findsOneWidget);
    expect(find.text('Chi ha pagato'), findsOneWidget);
  });

  testWidgets('aggiungere una spesa la mostra nella cassa', (tester) async {
    await _pumpPhone(tester, CashierGroupScreen(group: _group()));

    await tester.tap(find.text('Spesa').first);
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextField, 'Descrizione (es. Cena)'),
      'Pizza',
    );
    await tester.enterText(find.widgetWithText(TextField, 'Importo'), '10');
    await tester.tap(find.text('Aggiungi'));
    await tester.pumpAndSettle();

    expect(find.text('Pizza'), findsWidgets);
  });

  testWidgets('registrare un pagamento lo salva nel Cassiere', (tester) async {
    await _pumpPhone(tester, CashierGroupScreen(group: _group()));

    await tester.tap(find.byTooltip('Altre azioni'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Registra pagamento'));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Importo'), '5');
    await tester.tap(find.text('Registra'));
    await tester.pumpAndSettle();

    final prefs = await SharedPreferences.getInstance();
    final saved = jsonDecode(prefs.getString('bl_cashier_groups_v1')!) as List;
    final payments = (saved.first as Map)['payments'] as List;
    expect(payments, hasLength(1));
    expect((payments.first as Map)['amount_minor'], 500);
  });

  testWidgets('modificare una spesa esistente salva il nuovo importo', (
    tester,
  ) async {
    final group = CashierGroup(
      id: 1,
      name: 'Vacanza',
      members: [
        CashierPerson(id: 1, name: 'Marco'),
        CashierPerson(id: 2, name: 'Luca'),
      ],
      expenses: [
        CashierExpense(
          id: 5,
          description: 'Pizza',
          amountMinor: 1000,
          paidById: 1,
          memberIds: const [1, 2],
        ),
      ],
    );
    await _pumpPhone(tester, CashierGroupScreen(group: group));

    await tester.tap(find.text('Pizza').first);
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Importo'), '20');
    await tester.tap(find.text('Salva'));
    await tester.pumpAndSettle();

    final prefs = await SharedPreferences.getInstance();
    final saved = jsonDecode(prefs.getString('bl_cashier_groups_v1')!) as List;
    final expenses = (saved.first as Map)['expenses'] as List;
    expect((expenses.first as Map)['amount_minor'], 2000);
  });

  testWidgets('la home del Cassiere parte vuota senza errori', (tester) async {
    await _pumpPhone(tester, const CashierHomeScreen());

    expect(find.textContaining('Nessun'), findsWidgets);
  });
}
