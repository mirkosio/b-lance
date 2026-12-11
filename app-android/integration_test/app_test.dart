// Test su device o emulatore vero:
//   flutter test integration_test -d <device>
//   (per il flusso di registrazione serve anche
//    --dart-define=API_URL=http://10.0.2.2:<porta> e il backend locale acceso)
// Verifica che l'app parta, arrivi all'accesso e che la registrazione apra
// davvero la shell dell'account contro un server.

import 'package:blance/main.dart' as app;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';

/// Pompa finché il finder non trova qualcosa (o scade): l'avvio è asincrono.
Future<void> _waitFor(
  WidgetTester tester,
  Finder finder, {
  Duration timeout = const Duration(seconds: 30),
}) async {
  final deadline = DateTime.now().add(timeout);
  while (DateTime.now().isBefore(deadline)) {
    await tester.pump(const Duration(milliseconds: 250));
    if (finder.evaluate().isNotEmpty) return;
  }
  fail('Non trovato entro $timeout: $finder');
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  // La registrazione crea un account vero: si esegue solo contro un backend
  // locale (emulatore -> host), mai contro la produzione per sbaglio.
  const apiBase = String.fromEnvironment('API_URL');
  final localBackend =
      apiBase.contains('10.0.2.2') ||
      apiBase.contains('127.0.0.1') ||
      apiBase.contains('localhost');

  testWidgets('parte e mostra la schermata di accesso', (tester) async {
    app.main();
    await _waitFor(tester, find.text('Entra'));
    expect(find.text('Email'), findsOneWidget);
    expect(find.text('Password'), findsOneWidget);
  });

  testWidgets('registrazione contro il backend: si arriva alla shell', (
    tester,
  ) async {
    app.main();
    await _waitFor(tester, find.text('Entra'));

    await tester.tap(find.text('Non hai ancora un account? Registrati'));
    await tester.pumpAndSettle();

    final email = 'e2e-${DateTime.now().millisecondsSinceEpoch}@example.com';
    await tester.enterText(find.widgetWithText(TextField, 'Nome'), 'E2E');
    await tester.enterText(find.widgetWithText(TextField, 'Email'), email);
    await tester.enterText(
      find.widgetWithText(TextField, 'Password'),
      'secret123',
    );
    await tester.tap(find.text('Crea account'));

    // La registrazione fa rete vera: la home dell'account deve comparire.
    await _waitFor(tester, find.textContaining('Ciao, E2E'));
    expect(find.textContaining('Ciao, E2E'), findsWidgets);
  }, skip: !localBackend);
}
