// Test su device o emulatore vero:
//   flutter test integration_test -d <device>
// Verifica che l'app parta e arrivi alla schermata di accesso senza errori.

import 'package:blance/main.dart' as app;
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('parte e mostra la schermata di accesso', (tester) async {
    app.main();

    // Splash e avvio sono asincroni: attendo il pulsante invece di sperare
    // in un tempo fisso.
    final deadline = DateTime.now().add(const Duration(seconds: 30));
    while (DateTime.now().isBefore(deadline)) {
      await tester.pump(const Duration(milliseconds: 250));
      if (find.text('Entra').evaluate().isNotEmpty) break;
    }

    expect(find.text('Email'), findsOneWidget);
    expect(find.text('Password'), findsOneWidget);
    expect(find.text('Entra'), findsWidgets);
  });
}
