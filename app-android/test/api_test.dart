import 'dart:convert';
import 'dart:io';

import 'package:blance/api.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    // flutter_test sostituisce HttpClient con un finto client che risponde
    // 400 a tutto: qui serve il socket vero verso il server locale.
    HttpOverrides.global = null;
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
  });

  group('token', () {
    test('saveToken e loadToken: il token sopravvive a una nuova istanza', () async {
      final api = Api();
      await api.saveToken('token-persistente');
      expect(api.token, 'token-persistente');

      final reloaded = Api();
      await reloaded.loadToken();
      expect(reloaded.token, 'token-persistente');

      await api.saveToken(null);
      final loggedOut = Api();
      await loggedOut.loadToken();
      expect(loggedOut.token, isNull);
    });

    test('migra il token dalle vecchie SharedPreferences', () async {
      SharedPreferences.setMockInitialValues({'bl_token': 'token-vecchio'});
      final api = Api();
      await api.loadToken();
      expect(api.token, 'token-vecchio');

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('bl_token'), isNull);  // niente copia in chiaro
      final fresh = Api();
      await fresh.loadToken();
      expect(fresh.token, 'token-vecchio');
    });
  });

  group('onSessionExpired', () {
    test('una 401 la richiama una volta sola', () async {
      final server = await _startServer((request) async {
        request.response.statusCode = 401;
        request.response.headers.contentType = ContentType.json;
        request.response.write('{"detail":"Sessione scaduta"}');
      });
      addTearDown(() => server.close(force: true));

      final api = Api(base: _baseUrl(server));
      await api.saveToken('token-di-test');
      var expired = 0;
      api.onSessionExpired = () => expired++;

      await expectLater(api.me(), throwsA(isA<ApiException>()));
      expect(expired, 1);
    });

    test('una 200 non la richiama', () async {
      final server = await _startServer((request) async {
        request.response.headers.contentType = ContentType.json;
        request.response.write(
          jsonEncode({
            'user': {
              'id': 1,
              'name': 'Mario',
              'email': 'mario@example.com',
              'color': '#6366f1',
            },
          }),
        );
      });
      addTearDown(() => server.close(force: true));

      final api = Api(base: _baseUrl(server));
      await api.saveToken('token-di-test');
      var expired = 0;
      api.onSessionExpired = () => expired++;

      final user = await api.me();
      expect(user.name, 'Mario');
      expect(expired, 0);
    });
  });

  group('coda offline', () {
    test('un 400 scarta la mutazione e non blocca la successiva', () async {
      var calls = 0;
      final server = await _startServer((request) async {
        if (request.method == 'POST' &&
            request.uri.path == '/api/groups/1/expenses') {
          calls++;
          request.response.headers.contentType = ContentType.json;
          if (calls == 1) {
            request.response.statusCode = 400;
            request.response.write('{"detail":"Importo non valido"}');
          } else {
            request.response.write(jsonEncode(_expenseJson));
          }
        }
      });
      addTearDown(() => server.close(force: true));

      final api = Api(base: _baseUrl(server));
      await api.saveToken('token-di-test');

      await expectLater(
        api.addExpense(
          1,
          description: 'Cena',
          amount: '10.00',
          paidBy: 1,
          members: [1],
        ),
        throwsA(
          isA<ApiException>().having(
            (e) => e.message,
            'message',
            'Importo non valido',
          ),
        ),
      );
      expect(api.pendingMutationCount, 0);

      final expense = await api.addExpense(
        1,
        description: 'Taxi',
        amount: '5.00',
        paidBy: 1,
        members: [1],
      );
      expect(expense.id, 1);
      expect(api.pendingMutationCount, 0);
      expect(calls, 2);
    });

    test('un 500 la mantiene e un flush successivo la invia', () async {
      var calls = 0;
      final server = await _startServer((request) async {
        if (request.method == 'POST' &&
            request.uri.path == '/api/groups/1/expenses') {
          calls++;
          request.response.headers.contentType = ContentType.json;
          if (calls == 1) {
            request.response.statusCode = 500;
            request.response.write('{"detail":"Errore interno"}');
          } else {
            request.response.write(jsonEncode(_expenseJson));
          }
        }
      });
      addTearDown(() => server.close(force: true));

      final api = Api(base: _baseUrl(server));
      await api.saveToken('token-di-test');

      await expectLater(
        api.addExpense(
          1,
          description: 'Cena',
          amount: '10.00',
          paidBy: 1,
          members: [1],
        ),
        throwsA(isA<PendingSyncException>()),
      );
      expect(api.pendingMutationCount, 1);

      // La coda è persistita: una nuova istanza dello stesso utente la
      // ritrova e la invia con successo.
      final retry = Api(base: _baseUrl(server))..token = 'token-di-test';
      await retry.flushPendingMutations();
      expect(retry.pendingMutationCount, 0);
      expect(calls, 2);
    });
  });

  group('joinLink', () {
    test('il QR e il link copiato puntano al server configurato', () {
      final api = Api(base: 'https://b-lance.test');
      expect(api.joinLink('ABC123'), 'https://b-lance.test/join/ABC123');
      expect(Api(base: 'http://10.0.2.2:8040').joinLink('X1'), 'http://10.0.2.2:8040/join/X1');
    });
  });

  group('describeError', () {
    test('ApiException: restituisce il messaggio del server', () {
      expect(
        describeError(ApiException(400, 'Importo non valido')),
        'Importo non valido',
      );
    });

    test('errore di rete: messaggio italiano e non vuoto', () {
      final message = describeError(
        SocketException('Connection refused'),
      );
      expect(message, isNotEmpty);
      expect(message, startsWith('Connessione fallita con il server'));
    });
  });
}

String _baseUrl(HttpServer server) => 'http://127.0.0.1:${server.port}';

Future<HttpServer> _startServer(
  Future<void> Function(HttpRequest request) handler,
) async {
  final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
  server.listen((request) async {
    try {
      await handler(request);
    } catch (_) {
      // Il client può chiudere la connessione prima della risposta.
    } finally {
      try {
        await request.response.close();
      } catch (_) {
        // Connessione già chiusa dal client: niente da fare.
      }
    }
  });
  return server;
}

const _expenseJson = <String, Object>{
  'id': 1,
  'description': 'Cena',
  'category': 'food',
  'amount_minor': 1000,
  'currency': 'EUR',
  'base_amount_minor': 1000,
  'base_currency': 'EUR',
  'fx_rate': '1.0',
  'paid_by': 1,
  'created_by': 1,
  'payer_name': 'Mario',
  'created_at': '2026-01-01T12:00:00+00:00',
  'split_method': 'even',
  'shares': [
    {'user_id': 1, 'amount_minor': 1000},
  ],
};
