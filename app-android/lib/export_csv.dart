import 'dart:io';
import 'dart:math';

import 'package:path_provider/path_provider.dart';
import 'package:share_plus/share_plus.dart';

import 'api.dart';
import 'categories.dart';
import 'models.dart';

/// CSV del gruppo, nello stesso formato dell'export del sito
/// (`/groups/{id}/export.csv`): stesse colonne, stessi numeri, stessa data.
String buildGroupCsv(GroupDetail detail, {DateTime? now}) {
  final b = StringBuffer();
  void row(List<String> cells) => b.writeln(cells.map(_esc).join(';'));

  final stamp = now ?? DateTime.now();
  String two(int v) => v.toString().padLeft(2, '0');
  String date(String? iso) {
    final d = DateTime.tryParse(iso ?? '')?.toLocal();
    return d == null ? '' : '${two(d.day)}/${two(d.month)}/${d.year}';
  }

  String nameOf(int userId) {
    for (final m in detail.members) {
      if (m.userId == userId) return m.name;
    }
    return '?';
  }

  row(['B-Lance', _safe(detail.name)]);
  row(['Valuta base', detail.baseCurrency]);
  row([
    'Generato',
    '${two(stamp.day)}/${two(stamp.month)}/${stamp.year} '
        '${two(stamp.hour)}:${two(stamp.minute)}',
  ]);
  row([]);

  row(['SALDI']);
  row(['Membro', 'Saldo', 'Valuta']);
  for (final m in detail.members) {
    row([
      _safe(m.name),
      _plain(m.netMinor, Meta.exponentOf(detail.baseCurrency)),
      detail.baseCurrency,
    ]);
  }
  row([]);

  row(['SPESE']);
  row([
    'Data',
    'Descrizione',
    'Categoria',
    'Stato',
    'Pagato da',
    'Importo',
    'Valuta',
    'Importo base',
    'Quote',
  ]);
  for (final e in detail.expenses) {
    final shares = e.shares
        .map(
          (s) =>
              '${_safe(nameOf(s.userId))}: '
              '${_plain(s.amountMinor, Meta.exponentOf(detail.baseCurrency))}',
        )
        .join('; ');
    row([
      date(e.createdAt),
      _safe(e.description),
      categoryInfo(e.category).label,
      e.voided ? 'Annullata' : 'Attiva',
      _safe(e.payerName),
      _plain(e.amountMinor, Meta.exponentOf(e.currency)),
      e.currency,
      _plain(e.baseAmountMinor, Meta.exponentOf(e.baseCurrency)),
      shares,
    ]);
  }
  row([]);

  row(['PAGAMENTI']);
  row(['Data', 'Da', 'A', 'Importo', 'Valuta', 'Nota']);
  for (final p in detail.payments) {
    row([
      date(p.createdAt),
      _safe(p.fromName),
      _safe(p.toName),
      _plain(p.amountMinor, Meta.exponentOf(p.currency)),
      p.currency,
      _safe(p.note),
    ]);
  }
  return b.toString();
}

/// Genera il CSV del gruppo e apre il foglio di condivisione di Android.
/// Il file resta nella cache dell'app: nessun permesso storage richiesto.
Future<void> shareGroupCsv(GroupDetail detail) async {
  final content = buildGroupCsv(detail);
  final dir = await getTemporaryDirectory();
  final safe = detail.name
      .replaceAll(RegExp(r'[^A-Za-z0-9À-ÿ _-]'), '')
      .trim()
      .replaceAll(' ', '-');
  final file = File('${dir.path}/b-lance-${safe.isEmpty ? 'gruppo' : safe}.csv');
  // BOM per Excel italiano.
  await file.writeAsString('\ufeff$content', encoding: const SystemEncoding());
  await SharePlus.instance.share(
    ShareParams(
      files: [XFile(file.path, mimeType: 'text/csv')],
      subject: 'B-Lance · ${detail.name}',
      text: 'Spese e saldi del gruppo ${detail.name}.',
    ),
  );
}

/// Importo in unità minori senza separatore delle migliaia: "1234,56".
/// Identico a `format_amount_plain` del server, così i due CSV coincidono.
String _plain(int minor, int exponent) {
  final negative = minor < 0;
  final text = (minor.abs() / pow(10, exponent)).toStringAsFixed(exponent);
  final value = exponent > 0 ? text.replaceAll('.', ',') : text.split('.').first;
  return '${negative ? '-' : ''}$value';
}

/// Neutralizza le formule CSV: Excel non deve eseguire testo scritto da un utente.
String _safe(String? value) {
  final text = value ?? '';
  if (text.isNotEmpty && '=+-@\t\r'.contains(text[0])) return "'$text";
  return text;
}

String _esc(String value) {
  final needs = value.contains(';') || value.contains('"') || value.contains('\n');
  final clean = value.replaceAll('"', '""');
  return needs ? '"$clean"' : clean;
}
