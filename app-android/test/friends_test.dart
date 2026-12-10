import 'package:blance/api.dart';
import 'package:blance/models.dart';
import 'package:blance/screens/friends_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeApi extends Api {
  _FakeApi(this.data);

  final FriendsData data;
  int accepted = 0;
  int removed = 0;
  String? requested;

  @override
  Future<FriendsData> friends() async => data;

  @override
  Future<void> acceptFriend(int otherId) async => accepted++;

  @override
  Future<void> removeFriend(int otherId) async => removed++;

  @override
  Future<void> requestFriend(String query) async => requested = query;
}

void main() {
  test('Friend.fromJson legge stato e direzione', () {
    final incoming = Friend.fromJson({
      'id': 7,
      'name': 'Luca',
      'handle': 'luca_1',
      'status': 'pending',
      'incoming': true,
    });
    expect(incoming.id, 7);
    expect(incoming.handle, 'luca_1');
    expect(incoming.accepted, false);
    expect(incoming.incoming, true);

    final accepted = Friend.fromJson({'id': 8, 'name': 'Anna', 'status': 'accepted'});
    expect(accepted.handle, '');
    expect(accepted.accepted, true);
    expect(accepted.incoming, false);
  });

  testWidgets('la schermata amici mostra codice, richieste e azioni', (tester) async {
    final api = _FakeApi(
      const FriendsData(
        friends: [
          Friend(
            id: 2,
            name: 'Luca',
            handle: 'luca_1',
            status: 'pending',
            incoming: true,
          ),
          Friend(
            id: 3,
            name: 'Anna',
            handle: 'anna',
            status: 'accepted',
            incoming: false,
          ),
        ],
        code: 'ABCD123456',
      ),
    );

    await tester.pumpWidget(MaterialApp(home: FriendsScreen(api: api)));
    await tester.pumpAndSettle();

    expect(find.text('ABCD123456'), findsOneWidget);
    expect(find.text('Luca'), findsOneWidget);
    expect(find.text('@anna'), findsOneWidget);

    await tester.tap(find.text('Accetta'));
    await tester.pumpAndSettle();
    expect(api.accepted, 1);

    await tester.tap(find.byTooltip('Rimuovi amico'));
    await tester.pumpAndSettle();
    expect(api.removed, 1);
  });
}
