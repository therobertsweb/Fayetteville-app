import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../data/api.dart';
import '../data/editorial.dart';
import '../data/local_store.dart';
import '../data/publisher.dart';
import '../data/promotions.dart';
import '../data/repository.dart';
import 'article_editor.dart';
import 'article_link.dart';
import 'drafts.dart';
import 'home.dart' show Notice, message;
import 'reader.dart';

class MyArticlesPage extends StatefulWidget {
  const MyArticlesPage({
    super.key,
    required this.repository,
    required this.session,
    this.showServer = false,
  });
  final Repository repository;
  final Session session;
  final bool showServer;
  @override
  State<MyArticlesPage> createState() => _MyArticlesPageState();
}

class _MyArticlesPageState extends State<MyArticlesPage> {
  late bool submitted = widget.showServer;
  late Future<List<Json>> data = load();
  int? loadedOwner;
  @override
  void initState() {
    super.initState();
    loadedOwner = widget.session.userId;
    widget.session.addListener(accountChanged);
  }

  void accountChanged() {
    if (loadedOwner == widget.session.userId) return;
    loadedOwner = widget.session.userId;
    if (mounted) {
      setState(() {
        data = load();
      });
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(accountChanged);
    super.dispose();
  }

  Future<List<Json>> load() async {
    if (widget.session.expired) return [];
    final owner = widget.session.userId;
    final token = widget.session.token;
    final rows = <Json>[];
    String? cursor;
    final seen = <String>{};
    for (var page = 0; page < 100; page++) {
      final result = await widget.repository.api.request(
        '/me/posts${cursor == null ? '' : '?cursor=${Uri.encodeQueryComponent(cursor)}'}',
        token: token,
      );
      if (owner != widget.session.userId) return [];
      rows.addAll(List<Json>.from(result['data'] as List));
      cursor = result['next_cursor'] as String?;
      if (cursor == null) {
        final articles = rows.reversed.toList();
        if (widget.repository.promotions != null) {
          try {
            final purchases = await widget.repository.promotions!.mine(token);
            final newest = <int, Json>{};
            for (final purchase in purchases) {
              final articleId = purchase['article']?['id'];
              if (articleId is int) {
                newest.putIfAbsent(articleId, () => purchase);
              }
            }
            for (final article in articles) {
              final purchase = newest[article['id']];
              if (purchase != null) {
                article['app_promotion_status'] = purchase['status'];
                article['app_promotion_ends_at'] = purchase['ends_at'];
              }
            }
          } catch (_) {
            // Articles remain available while the independent service is down.
          }
        }
        return articles;
      }
      if (!seen.add(cursor)) break;
    }
    throw ApiFailure(
      'Could not load the complete article list. Please refresh and try again.',
    );
  }

  void refresh() => setState(() {
    data = load();
  });
  @override
  Widget build(BuildContext context) => Material(
    color: Theme.of(context).scaffoldBackgroundColor,
    child: SafeArea(
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.all(12),
            child: SegmentedButton<bool>(
              segments: const [
                ButtonSegment(value: false, label: Text('Device drafts')),
                ButtonSegment(value: true, label: Text('My server articles')),
              ],
              selected: {submitted},
              onSelectionChanged: (v) => setState(() {
                submitted = v.first;
                data = load();
              }),
            ),
          ),
          Expanded(
            child: !submitted
                ? DraftsPage(
                    repository: widget.repository,
                    session: widget.session,
                  )
                : FutureBuilder<List<Json>>(
                    key: ValueKey(loadedOwner),
                    future: data,
                    builder: (context, snapshot) => ListView(
                      padding: const EdgeInsets.all(16),
                      children: [
                        Text(
                          'My articles',
                          style: Theme.of(context).textTheme.headlineMedium,
                        ),
                        TextButton.icon(
                          onPressed: refresh,
                          icon: const Icon(Icons.refresh),
                          label: const Text('Refresh'),
                        ),
                        if (widget.session.expired)
                          const Notice(
                            'Sign in to see your articles on all devices.',
                          ),
                        if (snapshot.connectionState != ConnectionState.done)
                          const LinearProgressIndicator(),
                        if (snapshot.hasError)
                          Notice(
                            'Could not load your articles. ${snapshot.error}',
                          ),
                        if (snapshot.hasData &&
                            snapshot.data!.isEmpty &&
                            !widget.session.expired)
                          const Notice(
                            'No server articles yet. Your device drafts are in the first tab.',
                          ),
                        for (final post in snapshot.data ?? <Json>[])
                          Card(
                            child: Padding(
                              padding: const EdgeInsets.all(16),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    '${post['title']}',
                                    style: Theme.of(context)
                                        .textTheme
                                        .titleLarge,
                                  ),
                                  Text(
                                    '${post['status']} · Reads: ${post['views']} · Comments: ${post['comment_count']}',
                                  ),
                                  if (post['featured_until'] != null &&
                                      (post['promotion_status'] == 'approved' ||
                                          post['promotion_status'] == null))
                                    Text(
                                      'Sponsored placement through ${post['featured_until']}',
                                    ),
                                  if (post['promotion_status'] == 'pending')
                                    const Text(
                                      'Under review · awaiting editorial approval',
                                    ),
                                  if (post['promotion_status'] == 'rejected')
                                    const Text(
                                      'Promotion declined · contact the newsroom about your payment',
                                    ),
                                  if (post['app_promotion_status'] == 'pending')
                                    const Text(
                                      'Under review · awaiting article and payment verification',
                                    ),
                                  if (post['app_promotion_status'] ==
                                      'approved')
                                    Text(
                                      'App promotion active through ${post['app_promotion_ends_at']}',
                                    ),
                                  if (post['app_promotion_status'] ==
                                      'rejected')
                                    const Text(
                                      'Paid promotion declined · contact the newsroom about your payment',
                                    ),
                                  Wrap(
                                    spacing: 8,
                                    children: [
                                      if (post['status'] == 'draft')
                                        TextButton(
                                          onPressed: () async {
                                            try {
                                              await widget.repository.api.request(
                                                '/me/posts/${post['id']}/review',
                                                body: {},
                                                token: widget.session.token,
                                              );
                                              if (mounted) refresh();
                                            } catch (e) {
                                              if (context.mounted) {
                                                message(context, e);
                                              }
                                            }
                                          },
                                          child: const Text(
                                            'Request newsroom review',
                                          ),
                                        ),
                                      if (post['published'] == true)
                                        TextButton(
                                          onPressed: () => Navigator.push(
                                            context,
                                            MaterialPageRoute<void>(
                                              builder: (_) => ReaderPage(
                                                repository: widget.repository,
                                                id: post['id'],
                                                title: post['title'],
                                              ),
                                            ),
                                          ),
                                          child: const Text('Read'),
                                        ),
                                      if (post['can_edit'] == true)
                                        TextButton(
                                          onPressed: () async {
                                            await Navigator.push(
                                              context,
                                              MaterialPageRoute<void>(
                                                builder: (_) =>
                                                    OwnArticleEditor(
                                                      repository:
                                                          widget.repository,
                                                      post: post,
                                                    ),
                                              ),
                                            );
                                            if (mounted) refresh();
                                          },
                                          child: const Text('Edit'),
                                        ),
                                      if (post['published'] == true)
                                        OutlinedButton(
                                          onPressed: () async {
                                            await Navigator.push(
                                              context,
                                              MaterialPageRoute<void>(
                                                builder: (_) => PromotionPage(
                                                  openCheckout: true,
                                                  repository: widget.repository,
                                                  post: post,
                                                ),
                                              ),
                                            );
                                            if (mounted) refresh();
                                          },
                                          child: const Text('Promote article'),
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
        ],
      ),
    ),
  );
}

class PromotionPage extends StatefulWidget {
  const PromotionPage({
    super.key,
    required this.repository,
    required this.post,
    this.openCheckout = false,
  });
  final Repository repository;
  final Json post;
  final bool openCheckout;
  @override
  State<PromotionPage> createState() => _PromotionPageState();
}

class _PromotionPageState extends State<PromotionPage> {
  late final PromotionApi promotionApi =
      widget.repository.promotions ?? PromotionApi();
  bool busy = false;
  String? warning;
  String? checkoutError;
  Uri? registeredPaymentLink;
  int? registeredOwner;
  bool browserOpened = false;

  @override
  void initState() {
    super.initState();
    if (widget.openCheckout) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) checkout();
      });
    }
  }

  Future<void> checkout() async {
    if (busy) return;
    setState(() {
      busy = true;
      checkoutError = null;
    });
    var openingBrowser = false;
    try {
      final session = widget.repository.session;
      if (session == null || session.expired) {
        throw ApiFailure('Sign in before promoting your article.');
      }
      final owner = session.userId;
      {
        registeredPaymentLink = null;
        final key = 'promotion-request:$owner:${widget.post['id']}';
        final saved = await widget.repository.store.cached(key);
        final identifier = saved?['operation_id'] as String? ?? operationId();
        await widget.repository.store.cache(key, {'operation_id': identifier});
        final queueKey = 'promotion-outbox:$owner';
        final queue =
            await widget.repository.store.cached(queueKey) ??
            <String, dynamic>{};
        queue['${widget.post['id']}'] = identifier;
        await widget.repository.store.cache(queueKey, queue);
        registeredPaymentLink = promotionApi.paymentLink(
          articleId: widget.post['id'] as int,
          ownerId: owner ?? 0,
        );
        registeredOwner = owner;
        if (!browserOpened) {
          openingBrowser = true;
          browserOpened = await launchUrl(
            registeredPaymentLink!,
            mode: LaunchMode.externalApplication,
          );
          openingBrowser = false;
        }
        final result = await promotionApi.requestReview(
          articleId: widget.post['id'] as int,
          token: session.token,
          operationId: identifier,
        );
        if (!mounted || session.userId != owner) return;
        final remaining =
            await widget.repository.store.cached(queueKey) ??
            <String, dynamic>{};
        remaining.remove('${widget.post['id']}');
        await widget.repository.store.cache(queueKey, remaining);
        final status = result['data']?['status'];
        if (status != 'pending') {
          await widget.repository.store.cache(key, {
            'operation_id': operationId(),
          });
          throw ApiFailure(
            'This request has already been reviewed. Check My articles.',
          );
        }
        setState(
          () => warning = 'Under review · Your request is in the administrator inbox. Payment and article eligibility will be checked manually.',
        );
        registeredPaymentLink = promotionApi.paymentLink(
          articleId: widget.post['id'] as int,
          ownerId: session.userId ?? 0,
        );
        registeredOwner = owner;
      }
      openingBrowser = true;
      if (!browserOpened &&
          !await launchUrl(
            registeredPaymentLink!,
            mode: LaunchMode.externalApplication,
          )) {
        throw ApiFailure('Could not open Stripe. Please try again.');
      }
      browserOpened = true;
      if (mounted) {
        setState(
          () => warning = 'Under review · Your request has been sent to the administrator. Complete payment in Stripe and keep your receipt. The administrator will verify the payment and article before approving.',
        );
      }
    } catch (e) {
      if (mounted) {
        setState(
          () => checkoutError = openingBrowser
              ? 'The browser could not open. Your request is saved locally; copy the payment link below. $e'
              : 'Your request is saved on this device and will retry when the app reconnects. The administrator has not received it yet. If you paid, do not pay again. $e',
        );
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Promote your article')),
    body: ListView(
      padding: const EdgeInsets.all(24),
      children: [
        Text(
          '${widget.post['title']}',
          style: Theme.of(context).textTheme.headlineSmall,
        ),
        const SizedBox(height: 16),
        const Text('Copy this article link for the Stripe payment form:'),
        ArticleLink(repository: widget.repository, article: widget.post),
        const SizedBox(height: 16),
        Text(
          'USD 5.00 · 7 days',
          style: Theme.of(context).textTheme.titleLarge,
        ),
        const Notice(
          'Continue to send this article to the administrator for review and open Stripe for payment. Your request stays Under review until the administrator checks the article and payment. Confirm the final amount in Stripe.',
        ),
        FilledButton(
          onPressed: busy ? null : checkout,
          child: Text(busy ? 'Opening secure checkout…' : 'Continue to Stripe'),
        ),
        const Notice(
          'Already paid? Do not pay again. Keep your receipt while your promotion is reviewed.',
        ),
        if (checkoutError != null)
          Notice(checkoutError!, icon: Icons.error_outline),
        if (registeredPaymentLink != null &&
            registeredOwner == widget.repository.session?.userId)
          OutlinedButton.icon(
            onPressed: () async {
              await Clipboard.setData(
                ClipboardData(text: registeredPaymentLink.toString()),
              );
              if (context.mounted) {
                message(
                  context,
                  'Payment link copied. Open it in your browser.',
                );
              }
            },
            icon: const Icon(Icons.copy),
            label: const Text('Copy Stripe payment link'),
          ),
        if (warning != null) Notice(warning!),
      ],
    ),
  );
}

class OwnArticleEditor extends StatefulWidget {
  const OwnArticleEditor({
    super.key,
    required this.repository,
    required this.post,
  });
  final Repository repository;
  final Json post;
  @override
  State<OwnArticleEditor> createState() => _OwnArticleEditorState();
}

class _OwnArticleEditorState extends State<OwnArticleEditor> {
  late final title = TextEditingController(text: widget.post['title']);
  late final content = TextEditingController(text: widget.post['content']);
  late final categories = TextEditingController(
    text: widget.post['categories'] as String? ?? '',
  );
  bool busy = false;
  bool restoring = true, saved = false, conflict = false;
  Json? pending;
  late final owner = widget.repository.session?.userId;
  late String baseVersion = widget.post['version'] as String;
  late String cover = widget.post['photo_link'] as String? ?? '';
  String get key => 'own-edit:$owner:${widget.post['id']}';
  Future<void> writes = Future.value();
  String? localError;
  @override
  void initState() {
    super.initState();
    restore();
  }

  Future<void> restore() async {
    try {
      final cached = await widget.repository.store.cached(key);
      if (!mounted) return;
      if (cached != null && cached.isNotEmpty) {
        title.text = cached['title'];
        content.text = cached['content'];
        categories.text = cached['categories'];
        pending = cached['pending'] == null
            ? null
            : Map<String, dynamic>.from(cached['pending']);
        baseVersion = cached['base_version'] as String? ?? baseVersion;
        cover = cached['photo_link'] as String? ?? cover;
      }
    } catch (_) {
      localError =
          'Could not restore local edits. Keep this screen open until saved.';
    } finally {
      if (mounted) {
        for (final c in [title, content, categories]) {
          c.addListener(changed);
        }
        setState(() => restoring = false);
      }
    }
  }

  Future<void> persist() {
    final snapshot = {
      'title': title.text,
      'content': content.text,
      'categories': categories.text,
      'pending': pending,
      'base_version': baseVersion,
      'photo_link': cover,
    };
    final operation = writes.then(
      (_) => widget.repository.store.cache(key, snapshot),
    );
    writes = operation.catchError((Object _) {});
    return operation;
  }

  void changed() {
    if (restoring || saved) return;
    persist().catchError((Object _) {
      if (mounted) {
        setState(
          () => localError = 'Device storage could not save these edits. Keep this screen open.',
        );
      }
    });
  }

  @override
  void dispose() {
    title.dispose();
    content.dispose();
    categories.dispose();
    super.dispose();
  }

  Future<void> save() async {
    if (busy || restoring) return;
    setState(() => busy = true);
    try {
      final session = widget.repository.session!;
      final token = session.token;
      if (session.userId != owner || owner != widget.post['author']['id']) {
        throw ApiFailure('Sign in with the article owner account.');
      }
      if (pending == null) {
        final media =
            await Publisher(
              widget.repository.api,
              widget.repository.store,
            ).prepareMedia(
              {
                ...widget.post,
                'title': title.text.trim(),
                'content': content.text,
                'photo_link': cover,
              },
              token,
              persist: false,
            );
        pending = {
          'operation_id': operationId(),
          'version': baseVersion,
          'title': media['title'],
          'content': media['content'],
          'photo_link': media['photo_link'],
          'categories': categories.text.trim(),
        };
      }
      await persist();
      final response = await widget.repository.api.request(
        '/me/posts/${widget.post['id']}',
        body: pending,
        token: token,
      );
      if (response['data']?['published'] == true) {
        await widget.repository.store.saveArticle(
          Map<String, dynamic>.from(response['data']),
        );
      }
      saved = true;
      await writes;
      await widget.repository.store.cache(key, {});
      if (mounted) {
        message(context, 'Article saved.');
        Navigator.pop(context);
      }
    } catch (e) {
      conflict = e is ApiFailure && e.status == 409;
      if (e is ApiFailure && !e.uncertain) {
        pending = null;
        await persist();
      }
      if (mounted) message(context, e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> reloadServer() async {
    final yes = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Replace local edits with the server version?'),
        content: const Text(
          'Copy any text you want to keep first. This discards the edits saved on this device for this article.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Keep editing'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Reload server version'),
          ),
        ],
      ),
    );
    if (yes != true || !mounted) return;
    setState(() => busy = true);
    try {
      final session = widget.repository.session!;
      if (session.userId != owner) throw ApiFailure('Your account changed.');
      final response = await widget.repository.api.request(
        '/me/posts/${widget.post['id']}',
        token: session.token,
      );
      if (!mounted || session.userId != owner) return;
      final post = response['data'] as Json;
      pending = null;
      baseVersion = post['version'];
      cover = post['photo_link'] as String? ?? '';
      title.text = post['title'];
      content.text = post['content'];
      categories.text = post['categories'] ?? '';
      conflict = false;
      await persist();
    } catch (e) {
      if (mounted) message(context, e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Edit my article')),
    body: ListView(
      padding: const EdgeInsets.all(24),
      children: [
        const Notice(
          'Edits are kept on this device until you save them to the server. Published articles stay public. Keep this screen open until saving finishes.',
        ),
        if (restoring) const LinearProgressIndicator(),
        if (localError != null) Notice(localError!),
        if (conflict) ...[
          const Notice(
            'The server version changed. Your edits are still saved locally; copy any text you want to keep before reloading.',
          ),
          TextButton(
            onPressed: busy ? null : reloadServer,
            child: const Text('Reload current server article'),
          ),
        ],
        TextField(
          controller: title,
          maxLength: 100,
          readOnly: restoring || busy || pending != null,
          decoration: const InputDecoration(labelText: 'Title'),
        ),
        TextField(
          controller: categories,
          readOnly: restoring || busy || pending != null,
          decoration: const InputDecoration(
            labelText: 'Categories (comma-separated)',
          ),
        ),
        ArticleEditor(
          controller: content,
          repository: widget.repository,
          readOnly: restoring || busy || pending != null,
        ),
        FilledButton(
          onPressed: restoring || busy ? null : save,
          child: Text(
            busy
                ? 'Saving…'
                : pending == null
                ? 'Save changes'
                : 'Retry same save',
          ),
        ),
      ],
    ),
  );
}
