import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../data/api.dart';
import '../data/local_store.dart';
import '../data/repository.dart';
import 'home.dart' show message;

/// Resolves the same public article address used by the reader's share action.
class ArticleLink extends StatefulWidget {
  const ArticleLink({
    super.key,
    required this.repository,
    required this.article,
  });
  final Repository repository;
  final Json article;

  @override
  State<ArticleLink> createState() => _ArticleLinkState();
}

class _ArticleLinkState extends State<ArticleLink> {
  late Future<Uri> link = load();

  Future<Uri> load() async {
    var article = widget.article;
    if ((article['url'] as String? ?? '').isEmpty) {
      article = await widget.repository.article(article['id'] as int);
    }
    final slug = article['url'] as String?;
    if (slug == null || slug.isEmpty) {
      throw ApiFailure('The article link is unavailable.');
    }
    return Api.site.resolve('/blog/${Uri.encodeComponent(slug)}');
  }

  @override
  Widget build(BuildContext context) => FutureBuilder<Uri>(
    future: link,
    builder: (context, snapshot) {
      if (snapshot.hasError) {
        return TextButton.icon(
          onPressed: () => setState(() => link = load()),
          icon: const Icon(Icons.refresh),
          label: const Text('Article link unavailable · Retry'),
        );
      }
      if (!snapshot.hasData) return const Text('Loading article link…');
      final url = snapshot.data.toString();
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SelectableText(url),
          OutlinedButton.icon(
            icon: const Icon(Icons.copy),
            label: const Text('Copy article link'),
            onPressed: () async {
              try {
                await Clipboard.setData(ClipboardData(text: url));
                if (context.mounted)
                  message(
                    context,
                    'Article link copied. Paste it into the Stripe form.',
                  );
              } catch (_) {
                if (context.mounted)
                  message(
                    context,
                    'Could not copy. Select the link above to copy it manually.',
                  );
              }
            },
          ),
        ],
      );
    },
  );
}
