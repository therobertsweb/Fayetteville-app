import 'package:flutter/material.dart';

import '../data/editorial.dart';
import '../data/local_store.dart';
import '../data/promotions.dart';
import '../data/repository.dart';
import 'article_link.dart';
import 'home.dart' show Notice, message;
import 'reader.dart';
import 'responsive.dart';

class PromotionManagementPage extends StatefulWidget {
  const PromotionManagementPage({
    super.key,
    required this.gateway,
    required this.repository,
    this.promotionApi,
  });

  final EditorialGateway gateway;
  final Repository repository;
  final PromotionApi? promotionApi;

  @override
  State<PromotionManagementPage> createState() =>
      _PromotionManagementPageState();
}

class _PromotionManagementPageState extends State<PromotionManagementPage> {
  late final PromotionApi promotionApi =
      widget.promotionApi ?? widget.repository.promotions ?? PromotionApi();
  List<Json> promotions = [];
  String? error;
  bool loading = false;
  bool removing = false;
  int generation = 0;

  @override
  void initState() {
    super.initState();
    widget.gateway.session.addListener(accountChanged);
    load();
  }

  void accountChanged() {
    promotions = [];
    load();
  }

  @override
  void dispose() {
    generation++;
    widget.gateway.session.removeListener(accountChanged);
    super.dispose();
  }

  Future<void> load() async {
    final version = ++generation;
    setState(() {
      loading = true;
      error = null;
    });
    try {
      final result = await promotionApi.active(widget.gateway.session.token);
      if (mounted && generation == version) {
        setState(() => promotions = result);
      }
    } catch (e) {
      if (mounted && generation == version) {
        setState(() {
          promotions = [];
          error = '$e';
        });
      }
    } finally {
      if (mounted && generation == version) setState(() => loading = false);
    }
  }

  Future<void> remove(Json promotion) async {
    if (removing) return;
    final article = promotion['article'] as Json;
    final owner = widget.gateway.session.userId;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Remove from promotion?'),
        content: Text(
          '“${article['title']}” will stop appearing in Promoted This Week. '
          'The article will not be deleted and the payment will not be changed.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Remove'),
          ),
        ],
      ),
    );
    if (confirmed != true ||
        !mounted ||
        owner != widget.gateway.session.userId) {
      return;
    }
    setState(() => removing = true);
    try {
      await promotionApi.remove(
        promotion['id'] as int,
        widget.gateway.session.token,
        version: promotion['version'] as int,
      );
      if (mounted) message(context, 'Article removed from promotion.');
    } catch (e) {
      if (mounted) message(context, e);
    } finally {
      if (mounted) {
        setState(() => removing = false);
        await load();
      }
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text('Active promotions'),
      actions: [
        IconButton(
          tooltip: 'Refresh active promotions',
          onPressed: loading || removing ? null : load,
          icon: const Icon(Icons.refresh),
        ),
      ],
    ),
    body: SafeArea(
      child: ContentWidth(
        child: ListView(
          padding: const EdgeInsets.all(20),
          children: [
            Text(
              'Promoted This Week',
              style: Theme.of(context).textTheme.headlineMedium,
            ),
            const SizedBox(height: 8),
            const Text(
              'Remove an approved article from the advertising session without deleting the article.',
            ),
            if (loading || removing) const LinearProgressIndicator(),
            if (error != null) Notice(error!),
            if (!loading && error == null && promotions.isEmpty)
              const Notice('There are no active promoted articles.'),
            for (final promotion in promotions)
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '${promotion['article']['title']}',
                        style: Theme.of(context).textTheme.titleLarge,
                      ),
                      const SizedBox(height: 8),
                      Text(
                        'Promoted by ${promotion['user']['username']} · Article #${promotion['article']['id']}',
                      ),
                      if (promotion['starts_at'] is String &&
                          promotion['ends_at'] is String)
                        Text(
                          'Placement: ${promotion['starts_at']} to ${promotion['ends_at']}',
                        ),
                      ArticleLink(
                        repository: widget.repository,
                        article: promotion['article'] as Json,
                      ),
                      Wrap(
                        spacing: 8,
                        children: [
                          TextButton.icon(
                            onPressed: () => Navigator.push(
                              context,
                              MaterialPageRoute<void>(
                                builder: (_) => ReaderPage(
                                  repository: widget.repository,
                                  id: promotion['article']['id'] as int,
                                  title:
                                      promotion['article']['title'] as String,
                                ),
                              ),
                            ),
                            icon: const Icon(Icons.article_outlined),
                            label: const Text('Read article'),
                          ),
                          OutlinedButton.icon(
                            onPressed: removing
                                ? null
                                : () => remove(promotion),
                            icon: const Icon(Icons.remove_circle_outline),
                            label: const Text('Remove from promotion'),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    ),
  );
}
