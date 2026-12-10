import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../api.dart';
import '../models.dart';
import '../ui.dart';

/// Amici: codice personale, richieste in arrivo/uscita e rimozione.
class FriendsScreen extends StatefulWidget {
  const FriendsScreen({super.key, required this.api});

  final Api api;

  @override
  State<FriendsScreen> createState() => _FriendsScreenState();
}

class _FriendsScreenState extends State<FriendsScreen> {
  late Future<FriendsData> _future = widget.api.friends();
  final _query = TextEditingController();
  bool _busy = false;

  @override
  void dispose() {
    _query.dispose();
    super.dispose();
  }

  void _reload() => setState(() => _future = widget.api.friends());

  Future<void> _run(Future<void> Function() action, String done) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      await action();
      if (!mounted) return;
      _reload();
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(done)));
    } on ApiException catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(e.message)));
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(describeError(e))));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _add() async {
    final query = _query.text.trim();
    if (query.isEmpty) return;
    await _run(() => widget.api.requestFriend(query), 'Richiesta inviata');
    _query.clear();
  }

  @override
  Widget build(BuildContext context) {
    final muted = mutedOn(context);
    final accent = Theme.of(context).colorScheme.primary;
    return Scaffold(
      body: SafeArea(
        child: FutureBuilder<FriendsData>(
          future: _future,
          builder: (context, snapshot) {
            if (snapshot.connectionState == ConnectionState.waiting) {
              return const Center(child: CircularProgressIndicator());
            }
            if (snapshot.hasError) {
              return Center(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        describeError(snapshot.error!),
                        textAlign: TextAlign.center,
                        style: TextStyle(color: muted),
                      ),
                      const SizedBox(height: 12),
                      FilledButton(
                        onPressed: _reload,
                        child: const Text('Riprova'),
                      ),
                    ],
                  ),
                ),
              );
            }
            final data = snapshot.data!;
            return ListView(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 32),
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        'Amici',
                        style: Theme.of(context).textTheme.headlineSmall,
                      ),
                    ),
                    TextButton(
                      onPressed: () => Navigator.pop(context),
                      child: const Text('Chiudi'),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(16),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('Il tuo codice', style: TextStyle(fontSize: 13, color: muted)),
                        Row(
                          children: [
                            Expanded(
                              child: SelectableText(
                                data.code,
                                style: const TextStyle(
                                  fontSize: 20,
                                  fontWeight: FontWeight.w800,
                                  letterSpacing: 2,
                                ),
                              ),
                            ),
                            IconButton(
                              tooltip: 'Copia il codice',
                              icon: const Icon(Icons.copy, size: 20),
                              onPressed: () async {
                                await Clipboard.setData(ClipboardData(text: data.code));
                                if (!context.mounted) return;
                                ScaffoldMessenger.of(context).showSnackBar(
                                  const SnackBar(content: Text('Codice copiato')),
                                );
                              },
                            ),
                          ],
                        ),
                        Text(
                          'Chi lo riceve può aggiungerti come amico.',
                          style: TextStyle(fontSize: 12.5, color: muted),
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
                    child: Row(
                      children: [
                        Expanded(
                          child: TextField(
                            controller: _query,
                            textInputAction: TextInputAction.done,
                            onSubmitted: (_) => _add(),
                            decoration: const InputDecoration(
                              labelText: 'Aggiungi un amico',
                              hintText: '@username o codice',
                            ),
                          ),
                        ),
                        const SizedBox(width: 8),
                        IconButton.filled(
                          tooltip: 'Invia la richiesta',
                          onPressed: _busy ? null : _add,
                          icon: _busy
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(strokeWidth: 2),
                                )
                              : const Icon(Icons.person_add_alt_1, size: 20),
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                if (data.friends.isEmpty)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 24),
                    child: Text(
                      'Nessun amico per ora: condividi il codice o aggiungine uno.',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: muted),
                    ),
                  )
                else
                  Card(
                    child: Column(
                      children: [
                        for (var i = 0; i < data.friends.length; i++) ...[
                          if (i > 0) const Divider(indent: 16, endIndent: 16),
                          _friendTile(data.friends[i], accent, muted),
                        ],
                      ],
                    ),
                  ),
              ],
            );
          },
        ),
      ),
    );
  }

  Widget _friendTile(Friend f, Color accent, Color muted) {
    final Widget trailing;
    if (f.accepted) {
      trailing = IconButton(
        tooltip: 'Rimuovi amico',
        icon: Icon(Icons.person_remove_outlined, size: 20, color: muted),
        onPressed: _busy
            ? null
            : () => _run(
                  () => widget.api.removeFriend(f.id),
                  'Amico rimosso',
                ),
      );
    } else if (f.incoming) {
      trailing = FilledButton(
        onPressed: _busy
            ? null
            : () => _run(
                  () => widget.api.acceptFriend(f.id),
                  'Ora siete amici',
                ),
        child: const Text('Accetta'),
      );
    } else {
      trailing = Text('In attesa', style: TextStyle(fontSize: 12.5, color: muted));
    }
    return ListTile(
      leading: CircleAvatar(
        backgroundColor: accent.withValues(alpha: 0.15),
        child: Text(
          f.name.isEmpty ? '?' : f.name[0].toUpperCase(),
          style: TextStyle(color: accent, fontWeight: FontWeight.w800),
        ),
      ),
      title: Text(f.name),
      subtitle: Text(
        f.handle.isEmpty ? 'senza username' : '@${f.handle}',
        style: TextStyle(fontSize: 12.5, color: muted),
      ),
      trailing: trailing,
    );
  }
}
