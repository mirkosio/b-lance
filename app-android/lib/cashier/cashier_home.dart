part of 'cashier_screen.dart';

class CashierHomeScreen extends StatefulWidget {
  const CashierHomeScreen({super.key});

  @override
  State<CashierHomeScreen> createState() => _CashierHomeScreenState();
}

class _CashierHomeScreenState extends State<CashierHomeScreen> {
  final List<CashierGroup> _groups = [];
  bool _loaded = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_cashierKey);
      if (raw == null) {
        if (!mounted) return;
        setState(() => _loaded = true);
        return;
      }
      final decoded = jsonDecode(raw) as List<dynamic>;
      if (!mounted) return;
      setState(() {
        _groups
          ..clear()
          ..addAll(
            decoded
                .map((e) => CashierGroup.fromJson(e as Map<String, dynamic>))
                .toList(),
          );
        _loaded = true;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() => _loaded = true);
    }
  }

  Future<void> _persist() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(
        _cashierKey,
        jsonEncode(_groups.map((g) => g.toJson()).toList()),
      );
    } catch (_) {}
  }

  Future<void> _createGroup() async {
    final name = TextEditingController();
    final ok = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Nuovo gruppo cassiere'),
        content: TextField(
          controller: name,
          autofocus: true,
          decoration: const InputDecoration(labelText: 'Nome (es. Vacanza)'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, null),
            child: const Text('Annulla'),
          ),
          FilledButton(
            onPressed: () {
              final v = name.text.trim();
              Navigator.pop(ctx, v.isEmpty ? null : v);
            },
            child: const Text('Crea'),
          ),
        ],
      ),
    );
    if (ok == null || !mounted) return;
    final currencies = Meta.currencies.isNotEmpty
        ? Meta.currencies
        : _fallbackCurrencies;
    final currency = await showCurrencyPicker(
      context,
      currencies: currencies,
      selected: 'EUR',
      title: 'Valuta del gruppo',
    );
    if (currency == null || !mounted) return;
    setState(() {
      _groups.add(
        CashierGroup(
          id: DateTime.now().millisecondsSinceEpoch % 1000000000,
          name: ok,
          currency: currency,
          members: [CashierPerson(id: 1, name: 'Tu')],
          expenses: [],
        ),
      );
    });
    await _persist();
  }

  Future<void> _deleteGroup(CashierGroup group) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Eliminare il gruppo?'),
        content: const Text(
          'Verrà eliminato dalla cassa locale, senza recupero.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Indietro'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Elimina'),
          ),
        ],
      ),
    );
    if (ok != true) return;
    setState(() => _groups.removeWhere((g) => g.id == group.id));
    await _persist();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 16,
        title: const LogoMark(size: 32),
        actions: [
          IconButton(
            tooltip: 'Nuovo gruppo',
            onPressed: _createGroup,
            icon: const Icon(Icons.add),
          ),
        ],
      ),
      body: SafeArea(
        child: !_loaded
            ? ListView(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
                children: const [
                  Skeleton(height: 84, radius: 16),
                  SizedBox(height: 12),
                  Skeleton(height: 84, radius: 16),
                  SizedBox(height: 12),
                  Skeleton(height: 84, radius: 16),
                ],
              )
            : _groups.isEmpty
            ? Center(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const LogoMark(size: 62),
                      const SizedBox(height: 14),
                      const Text(
                        'Nessun gruppo cassiere',
                        textAlign: TextAlign.center,
                        style: TextStyle(fontFamily: 'Fraunces', fontSize: 26),
                      ),
                      const SizedBox(height: 8),
                      Text(
                        'Crea un gruppo locale: funziona senza account e senza rete.',
                        textAlign: TextAlign.center,
                        style: TextStyle(color: mutedOn(context), fontSize: 14),
                      ),
                      const SizedBox(height: 20),
                      FilledButton(
                        onPressed: _createGroup,
                        child: const Text('Nuovo gruppo'),
                      ),
                    ],
                  ),
                ),
              )
            : ListView(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
                children: [
                  for (final g in _groups) ...[
                    _CashierGroupTile(
                      group: g,
                      onOpen: () {
                        Navigator.of(context).push(
                          MaterialPageRoute(
                            builder: (_) => CashierGroupScreen(group: g),
                          ),
                        );
                      },
                      onDelete: () => _deleteGroup(g),
                    ),
                    const SizedBox(height: 12),
                  ],
                ],
              ),
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: _createGroup,
        icon: const Icon(Icons.add),
        label: const Text('Gruppo'),
      ),
    );
  }
}

class _CashierGroupTile extends StatelessWidget {
  const _CashierGroupTile({
    required this.group,
    required this.onOpen,
    required this.onDelete,
  });
  final CashierGroup group;
  final VoidCallback onOpen;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    return Card(
      child: InkWell(
        onTap: () {
          hapticTap();
          onOpen();
        },
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Row(
            children: [
              Container(
                width: 46,
                height: 46,
                decoration: BoxDecoration(
                  color: sage.withValues(alpha: 0.13),
                  borderRadius: BorderRadius.circular(14),
                ),
                alignment: Alignment.center,
                child: Text(
                  group.name.characters.first.toUpperCase(),
                  style: TextStyle(
                    color: Theme.of(context).brightness == Brightness.dark
                        ? sage
                        : sageInk,
                    fontWeight: FontWeight.w800,
                    fontSize: 19,
                  ),
                ),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      group.name,
                      style: const TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 15.5,
                      ),
                    ),
                    const SizedBox(height: 3),
                    Text(
                      '${group.members.length} membri · ${group.expenses.length} spese · ${group.currency}',
                      style: TextStyle(fontSize: 12.5, color: mutedOn(context)),
                    ),
                  ],
                ),
              ),
              IconButton(
                tooltip: 'Elimina',
                onPressed: () {
                  hapticTap();
                  onDelete();
                },
                icon: const Icon(Icons.delete_outline, size: 20),
                color: negOn(context),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

