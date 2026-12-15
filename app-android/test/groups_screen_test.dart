import 'package:blance/api.dart';
import 'package:blance/models.dart';
import 'package:blance/screens/groups_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeApi extends Api {
  _FakeApi(this.result);

  final Future<List<GroupSummary>> Function() result;

  @override
  Future<List<GroupSummary>> groups() => result();
}

GroupSummary _group(int id, String name) => GroupSummary(
  id: id,
  name: name,
  baseCurrency: 'EUR',
  inviteCode: 'CODE$id',
  memberCount: 2,
  netMinor: 1250,
  totalExpensesMinor: 5000,
);

Future<void> _pump(WidgetTester tester, Api api) async {
  await tester.pumpWidget(
    MaterialApp(
      home: GroupsScreen(api: api, revision: 0, onChanged: () {}),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('elenca i gruppi ricevuti dal server', (tester) async {
    await _pump(
      tester,
      _FakeApi(() async => [_group(1, 'Weekend'), _group(2, 'Casa')]),
    );
    expect(find.text('Weekend'), findsOneWidget);
    expect(find.text('Casa'), findsOneWidget);
  });

  testWidgets('senza gruppi mostra lo stato vuoto con invito', (tester) async {
    await _pump(tester, _FakeApi(() async => []));
    expect(find.text('Nessun gruppo ancora'), findsOneWidget);
  });

  testWidgets('con un errore mostra Riprova', (tester) async {
    await _pump(
      tester,
      _FakeApi(() async => throw ApiException(500, 'Errore del server')),
    );
    expect(find.text('Riprova'), findsOneWidget);
  });
}
