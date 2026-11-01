
import 'package:firebase_auth/firebase_auth.dart';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import '../data/local/app_database.dart';
import '../models/case_model.dart';
import '../models/reminder_model.dart';
import '../repositories/case_repository.dart';
import '../services/firestore_service.dart';
import '../services/case_sync_service.dart';
import '../widgets/app_palette.dart';
import '../widgets/windows_desktop_ui.dart';

class WindowsHomeScreen extends StatefulWidget {
  const WindowsHomeScreen({super.key});

  @override
  State<WindowsHomeScreen> createState() => _WindowsHomeScreenState();
}

class _WindowsHomeScreenState extends State<WindowsHomeScreen> {
  final _search = TextEditingController();
  final _repository = CaseRepository(database: AppDatabase.instance);
  final _firestoreService = FirestoreService();

  bool _syncingCases = false;
  late final Stream<List<ReminderModel>> _remindersStream =
      _firestoreService.watchReminders(showCompleted: true);

  @override
  void initState() {
    super.initState();

    WidgetsBinding.instance.addPostFrameCallback((_) {
      _syncCases(showResult: false);
    });
  }

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  Future<void> _syncCases({bool showResult = true}) async {
    if (_syncingCases || FirebaseAuth.instance.currentUser == null) {
      return;
    }

    setState(() => _syncingCases = true);

    try {
      final result = await CaseSyncEngine(
        repository: _repository,
        dataSource: FirestoreCaseSyncDataSource(),
      ).sync();

      if (!mounted) return;

      final failed = result.failed > 0 ||
          result.conflicts > 0 ||
          result.rejected > 0 ||
          result.pullError != null;

      final changed =
          result.uploaded > 0 || result.downloaded > 0;

      if (showResult || failed) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              failed
                  ? 'Synchronization completed with some issues.'
                  : changed
                      ? 'Your cases have been synchronized.'
                      : 'Your cases are already up to date.',
            ),
          ),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Synchronization unavailable: $error'),
          ),
        );
      }
    } finally {
      if (mounted) {
        setState(() => _syncingCases = false);
      }
    }
  }

  void _runSearch() {
    final query = _search.text.trim();

    if (query.isEmpty) return;

    Navigator.of(context).pushNamed(
      '/search_cases',
      arguments: query,
    );
  }

  @override
  Widget build(BuildContext context) {
    User? user;

    try {
      user = FirebaseAuth.instance.currentUser;
    } catch (_) {
      user = null;
    }

    if (user == null) {
      return const Scaffold(
        backgroundColor: AppPalette.canvas,
        body: Center(
          child: WindowsMessageState(
            icon: Icons.lock_outline,
            title: 'Your workspace is protected',
            message: 'Sign in to access your legal workspace.',
          ),
        ),
      );
    }

    final name = (user.displayName ?? '').trim().isNotEmpty
        ? user.displayName!.trim()
        : (user.email ?? '').split('@').first;

    final now = DateTime.now();

    return Scaffold(
      backgroundColor: AppPalette.canvas,
      body: SafeArea(
        child: StreamBuilder<List<CaseModel>>(
          stream: _repository.watchCasesForCurrentUser(),
          builder: (context, caseSnapshot) {
            final cases = caseSnapshot.data ?? <CaseModel>[];

            final today = DateTime(now.year, now.month, now.day);
            final tomorrow = today.add(const Duration(days: 1));
            final horizon = today.add(const Duration(days: 14));

            final activeCases = cases.where((c) {
              return !c.isDeleted && !c.isCompleted;
            }).toList();

            final hearings = activeCases.where((c) {
              final date = c.nextHearingDate;

              return date != null &&
                  !date.isBefore(today) &&
                  date.isBefore(tomorrow);
            }).toList()
              ..sort(
                (a, b) => a.nextHearingDate!
                    .compareTo(b.nextHearingDate!),
              );

            final upcoming = activeCases.where((c) {
              final date = c.nextHearingDate;

              return date != null &&
                  !date.isBefore(tomorrow) &&
                  date.isBefore(horizon);
            }).toList()
              ..sort(
                (a, b) => a.nextHearingDate!
                    .compareTo(b.nextHearingDate!),
              );

            final urgent = activeCases.where((c) => c.isUrgent).length;
            final starred = activeCases.where((c) => c.isStarred).length;

            return StreamBuilder<List<ReminderModel>>(
              stream: _remindersStream,
              builder: (context, reminderSnapshot) {
                final reminders = (reminderSnapshot.data ??
                        <ReminderModel>[])
                    .where((r) => !r.isCompleted)
                    .toList()
                  ..sort(
                    (a, b) => a.dueDateTime.compareTo(b.dueDateTime),
                  );

                return LayoutBuilder(
                  builder: (context, constraints) {
                    final compact = constraints.maxWidth < 1120;

                    return SingleChildScrollView(
                      padding: const EdgeInsets.fromLTRB(
                        14, 12, 14, 18,
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          _TopToolbar(
                            search: _search,
                            syncing: _syncingCases,
                            onSearch: _runSearch,
                            onSync: () => _syncCases(),
                            user: user!,
                          ),

                          const SizedBox(height: 12),

                          if (compact)
                            _buildCompactLayout(
                              context,
                              name,
                              now,
                              cases,
                              activeCases,
                              hearings,
                              upcoming,
                              reminders,
                              urgent,
                              starred,
                              caseSnapshot,
                              reminderSnapshot,
                            )
                          else
                            _buildDesktopLayout(
                              context,
                              name,
                              now,
                              cases,
                              activeCases,
                              hearings,
                              upcoming,
                              reminders,
                              urgent,
                              starred,
                              caseSnapshot,
                              reminderSnapshot,
                            ),
                        ],
                      ),
                    );
                  },
                );
              },
            );
          },
        ),
      ),
    );
  }

  Widget _buildDesktopLayout(
    BuildContext context,
    String name,
    DateTime now,
    List<CaseModel> cases,
    List<CaseModel> active,
    List<CaseModel> hearings,
    List<CaseModel> upcoming,
    List<ReminderModel> reminders,
    int urgent,
    int starred,
    AsyncSnapshot<List<CaseModel>> caseSnapshot,
    AsyncSnapshot<List<ReminderModel>> reminderSnapshot,
  ) {
    return Column(
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              flex: 7,
              child: Column(
                children: [
                  _HeroBanner(name: name, date: now),
                  const SizedBox(height: 12),
                  const _QuickActions(),
                ],
              ),
            ),
            const SizedBox(width: 14),
            ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 270),
              child: _MiniCalendar(initialDate: now),
            ),
          ],
        ),

        const SizedBox(height: 12),

        if (caseSnapshot.hasError)
          _CompactError(
            message: 'Your local case register is unavailable.',
          ),

        if (reminderSnapshot.hasError)
          _CompactError(
            message: 'Your reminders are temporarily unavailable.',
          ),

        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              flex: 7,
              child: _SchedulePanel(
                hearings: hearings,
                upcoming: upcoming,
              ),
            ),
            const SizedBox(width: 14),
            Expanded(
              flex: 6,
              child: _WorkspacePanel(
                active: active.length,
                hearings: hearings.length,
                reminders: reminders.length,
              ),
            ),
            const SizedBox(width: 14),
            ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 270),
              child: _RemindersPanel(
                reminders: reminders,
                loading: reminderSnapshot.connectionState ==
                    ConnectionState.waiting,
                error: reminderSnapshot.hasError,
              ),
            ),
          ],
        ),

        const SizedBox(height: 12),

        _StatisticsStrip(
          active: active.length,
          hearings: upcoming.length,
          urgent: urgent,
          starred: starred,
        ),
      ],
    );
  }

  Widget _buildCompactLayout(
    BuildContext context,
    String name,
    DateTime now,
    List<CaseModel> cases,
    List<CaseModel> active,
    List<CaseModel> hearings,
    List<CaseModel> upcoming,
    List<ReminderModel> reminders,
    int urgent,
    int starred,
    AsyncSnapshot<List<CaseModel>> caseSnapshot,
    AsyncSnapshot<List<ReminderModel>> reminderSnapshot,
  ) {
    return Column(
      children: [
        _HeroBanner(name: name, date: now),
        const SizedBox(height: 14),
        const _QuickActions(),
        const SizedBox(height: 14),
        _MiniCalendar(initialDate: now),
        const SizedBox(height: 14),
        _SchedulePanel(
          hearings: hearings,
          upcoming: upcoming,
        ),
        const SizedBox(height: 14),
        _WorkspacePanel(
          active: active.length,
          hearings: hearings.length,
          reminders: reminders.length,
        ),
        const SizedBox(height: 14),
        _RemindersPanel(
          reminders: reminders,
          loading: reminderSnapshot.connectionState ==
              ConnectionState.waiting,
          error: reminderSnapshot.hasError,
        ),
        const SizedBox(height: 14),
        _StatisticsStrip(
          active: active.length,
          hearings: upcoming.length,
          urgent: urgent,
          starred: starred,
        ),
      ],
    );
  }
}

// -----------------------------------------------------------------------------
// TOP TOOLBAR
// -----------------------------------------------------------------------------

class _TopToolbar extends StatelessWidget {
  const _TopToolbar({
    required this.search,
    required this.syncing,
    required this.onSearch,
    required this.onSync,
    required this.user,
  });

  final TextEditingController search;
  final bool syncing;
  final VoidCallback onSearch;
  final VoidCallback onSync;
  final User user;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Expanded(
          child: Container(
            height: 43,
            decoration: BoxDecoration(
              color: AppPalette.cardBackground,
              borderRadius: BorderRadius.circular(11),
              border: Border.all(color: AppPalette.borderLight),
            ),
            child: TextField(
              controller: search,
              onSubmitted: (_) => onSearch(),
              style: const TextStyle(fontSize: 13),
              decoration: const InputDecoration(
                hintText: 'Search cases, clients, matters...',
                prefixIcon: Icon(Icons.search, size: 19),
                border: InputBorder.none,
                contentPadding: EdgeInsets.symmetric(vertical: 12),
              ),
            ),
          ),
        ),
        const SizedBox(width: 9),
        IconButton(
          tooltip: 'Synchronize cases',
          onPressed: syncing ? null : onSync,
          icon: syncing
              ? const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : const Icon(Icons.sync_rounded),
          color: AppPalette.primaryGreen,
        ),
        IconButton(
          tooltip: 'Notifications',
          onPressed: () => Navigator.of(context).pushNamed(
            '/notifications',
          ),
          icon: const Icon(Icons.notifications_none_rounded),
          color: AppPalette.primaryGreen,
        ),
        const SizedBox(width: 6),
        InkWell(
          borderRadius: BorderRadius.circular(10),
          onTap: () => Navigator.of(context).pushNamed('/profile'),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                CircleAvatar(
                  radius: 17,
                  backgroundColor: AppPalette.primaryGreen,
                  backgroundImage: (user.photoURL != null &&
                          user.photoURL!.trim().isNotEmpty)
                      ? NetworkImage(user.photoURL!.trim())
                      : null,
                  child: (user.photoURL == null ||
                          user.photoURL!.trim().isEmpty)
                      ? const Icon(Icons.person, color: Colors.white, size: 18)
                      : null,
                ),
                const SizedBox(width: 9),
                ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 145),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        user.displayName?.isNotEmpty == true
                            ? user.displayName!
                            : user.email ?? 'Advocate',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: AppPalette.textPrimary,
                        ),
                      ),
                      const Text(
                        'Advocate workspace',
                        style: TextStyle(
                          fontSize: 10,
                          color: AppPalette.textMuted,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

// -----------------------------------------------------------------------------
// HERO BANNER
// -----------------------------------------------------------------------------

class _HeroBanner extends StatelessWidget {
  const _HeroBanner({
    required this.name,
    required this.date,
  });

  final String name;
  final DateTime date;

  @override
  Widget build(BuildContext context) {
    final hour = date.hour;

    final greeting = hour < 12
        ? 'GOOD MORNING'
        : hour < 17
            ? 'GOOD AFTERNOON'
            : 'GOOD EVENING';

    return Container(
      height: 222,
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: AppPalette.deepGreen,
        borderRadius: BorderRadius.circular(11),
      ),
      child: Stack(
        fit: StackFit.expand,
        children: [
          Image.asset(
            'assets/images/led_hero_statue.png',
            fit: BoxFit.cover,
            alignment: Alignment.center,
            errorBuilder: (_, _, _) => Image.asset(
              'assets/images/Statue.png',
              fit: BoxFit.cover,
              alignment: Alignment.centerRight,
            ),
          ),

          DecoratedBox(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.centerLeft,
                end: Alignment.centerRight,
                colors: [
                  AppPalette.deepGreen.withValues(alpha: 0.97),
                  AppPalette.deepGreen.withValues(alpha: 0.76),
                  AppPalette.deepGreen.withValues(alpha: 0.12),
                ],
                stops: const [0, 0.48, 1],
              ),
            ),
          ),

          Padding(
            padding: const EdgeInsets.symmetric(
              horizontal: 27,
              vertical: 23,
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Text(
                  greeting,
                  style: const TextStyle(
                    color: AppPalette.accentGold,
                    fontSize: 11,
                    letterSpacing: 3,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  name.isEmpty ? 'Counsel' : name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontFamily: AppTypography.heading,
                    color: Colors.white,
                    fontSize: 37,
                    height: 1.1,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 8),
                const Text(
                  "Here's what's happening with your practice today.",
                  style: TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                  ),
                ),
                const SizedBox(height: 20),
                Row(
                  children: [
                    const Icon(
                      Icons.calendar_today_outlined,
                      color: Colors.white,
                      size: 16,
                    ),
                    const SizedBox(width: 9),
                    Text(
                      DateFormat('EEEE, d MMMM yyyy').format(date),
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 12,
                      ),
                    ),
                    const SizedBox(width: 19),
                    const Icon(
                      Icons.location_on_outlined,
                      color: Colors.white,
                      size: 16,
                    ),
                    const SizedBox(width: 6),
                    const Text(
                      'Your legal workspace',
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 12,
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),

          Positioned(
            right: 18,
            bottom: 22,
            child: Container(
              width: 3,
              height: 35,
              color: AppPalette.accentGold,
            ),
          ),
        ],
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// QUICK ACTIONS
// -----------------------------------------------------------------------------

class _QuickActions extends StatelessWidget {
  const _QuickActions();

  static const actions = <(String, String, IconData, String)>[
    ('Cases', 'View & manage all cases',
        Icons.folder_open_outlined, '/cases'),
    ('Calendar', 'Check hearings & appointments',
        Icons.calendar_month_outlined, '/calendar'),
    ('Reminders', 'Stay on top of important tasks',
        Icons.notifications_none_rounded, '/reminders'),
    ('Fees', 'Manage fees & payments',
        Icons.calculate_outlined, '/fee'),
    ('Starred', 'Your important cases',
        Icons.star_outline_rounded, '/starred'),
    ('Team', 'Manage your team',
        Icons.groups_2_outlined, '/team'),
  ];

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(15),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        borderRadius: BorderRadius.circular(11),
        border: Border.all(color: AppPalette.borderLight),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Quick Actions',
            style: TextStyle(
              fontFamily: AppTypography.heading,
              fontSize: 22,
              fontWeight: FontWeight.w700,
              color: AppPalette.textPrimary,
            ),
          ),
          const SizedBox(height: 3),
          const Text(
            'Access your most used features',
            style: TextStyle(
              color: AppPalette.textMuted,
              fontSize: 11,
            ),
          ),
          const SizedBox(height: 12),
          LayoutBuilder(
            builder: (context, constraints) {
              final width =
                  (constraints.maxWidth - 5 * 8).clamp(0.0, double.infinity) / 6;

              return Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  for (final action in actions)
                    SizedBox(
                      width: width,
                      child: _ActionCard(
                        title: action.$1,
                        description: action.$2,
                        icon: action.$3,
                        route: action.$4,
                      ),
                    ),
                ],
              );
            },
          ),
        ],
      ),
    );
  }
}

class _ActionCard extends StatefulWidget {
  const _ActionCard({
    required this.title,
    required this.description,
    required this.icon,
    required this.route,
  });

  final String title;
  final String description;
  final IconData icon;
  final String route;

  @override
  State<_ActionCard> createState() => _ActionCardState();
}

class _ActionCardState extends State<_ActionCard> {
  bool hovered = false;

  @override
  Widget build(BuildContext context) {
    return MouseRegion(
      onEnter: (_) => setState(() => hovered = true),
      onExit: (_) => setState(() => hovered = false),
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 160),
        transform: Matrix4.translationValues(
          0,
          hovered ? -2 : 0,
          0,
        ),
        padding: const EdgeInsets.all(11),
        decoration: BoxDecoration(
          color: AppPalette.cardBackground,
          borderRadius: BorderRadius.circular(9),
          border: Border.all(
            color: hovered
                ? AppPalette.accentGold
                : AppPalette.borderLight,
          ),
        ),
        child: InkWell(
          onTap: () => Navigator.of(context).pushNamed(widget.route),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Container(
                width: 46,
                height: 46,
                decoration: const BoxDecoration(
                  color: AppPalette.primaryGreen,
                  shape: BoxShape.circle,
                ),
                child: Icon(
                  widget.icon,
                  color: Colors.white,
                  size: 22,
                ),
              ),
              const SizedBox(height: 10),
              Text(
                widget.title,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontFamily: AppTypography.heading,
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                  color: AppPalette.textPrimary,
                ),
              ),
              const SizedBox(height: 5),
              Text(
                widget.description,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  color: AppPalette.textMuted,
                  fontSize: 10,
                  height: 1.4,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// MINI CALENDAR
// -----------------------------------------------------------------------------

class _MiniCalendar extends StatefulWidget {
  const _MiniCalendar({required this.initialDate});

  final DateTime initialDate;

  @override
  State<_MiniCalendar> createState() => _MiniCalendarState();
}

class _MiniCalendarState extends State<_MiniCalendar> {
  late DateTime month;
  late DateTime selected;

  @override
  void initState() {
    super.initState();
    month = DateTime(
      widget.initialDate.year,
      widget.initialDate.month,
    );
    selected = widget.initialDate;
  }

  void changeMonth(int delta) {
    setState(() {
      month = DateTime(month.year, month.month + delta);
    });
  }

  @override
  Widget build(BuildContext context) {
    final firstDay = DateTime(month.year, month.month, 1);
    final offset = firstDay.weekday % 7;
    final days = DateTime(month.year, month.month + 1, 0).day;

    final cells = <Widget>[];

    for (int i = 0; i < offset; i++) {
      cells.add(const SizedBox(height: 34));
    }

    for (int day = 1; day <= days; day++) {
      final date = DateTime(month.year, month.month, day);
      final isSelected =
          date.year == selected.year &&
          date.month == selected.month &&
          date.day == selected.day;

      final isToday =
          date.year == widget.initialDate.year &&
          date.month == widget.initialDate.month &&
          date.day == widget.initialDate.day;

      cells.add(
        InkWell(
          onTap: () => setState(() => selected = date),
          borderRadius: BorderRadius.circular(30),
          child: Container(
            height: 34,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: isSelected
                  ? AppPalette.primaryGreen
                  : Colors.transparent,
              shape: BoxShape.circle,
              border: isToday && !isSelected
                  ? Border.all(color: AppPalette.accentGold)
                  : null,
            ),
            child: Text(
              '$day',
              style: TextStyle(
                color: isSelected
                    ? Colors.white
                    : AppPalette.textPrimary,
                fontSize: 12,
                fontWeight: isSelected
                    ? FontWeight.w800
                    : FontWeight.w500,
              ),
            ),
          ),
        ),
      );
    }

    while (cells.length % 7 != 0) {
      cells.add(const SizedBox(height: 34));
    }

    return Container(
      padding: const EdgeInsets.fromLTRB(15, 14, 15, 13),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        borderRadius: BorderRadius.circular(11),
        border: Border.all(color: AppPalette.borderLight),
      ),
      child: Column(
        children: [
          Row(
            children: [
              const Icon(
                Icons.calendar_month_outlined,
                color: AppPalette.primaryGreen,
                size: 20,
              ),
              const SizedBox(width: 9),
              Expanded(
                child: Text(
                  DateFormat('MMMM yyyy').format(month),
                  style: TextStyle(
                    fontFamily: AppTypography.heading,
                    fontSize: 17,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
              IconButton(
                visualDensity: VisualDensity.compact,
                onPressed: () => changeMonth(-1),
                icon: const Icon(Icons.chevron_left, size: 20),
              ),
              IconButton(
                visualDensity: VisualDensity.compact,
                onPressed: () => changeMonth(1),
                icon: const Icon(Icons.chevron_right, size: 20),
              ),
            ],
          ),
          const Divider(color: AppPalette.borderLight),
          const SizedBox(height: 7),
         Row(
  children: [
    'Sun', 'Mon', 'Tue', 'Wed',
    'Thu', 'Fri', 'Sat',
  ].map((day) {
    return Expanded(
      child: Center(
        child: Text(
          day,
          style: const TextStyle(
            color: AppPalette.textMuted,
            fontSize: 10,
            fontWeight: FontWeight.w600,
          ),
        ),
      ),
    );
  }).toList(),
),
          const SizedBox(height: 9),
          GridView.count(
            crossAxisCount: 7,
            shrinkWrap: true,
            physics: const NeverScrollableScrollPhysics(),
            childAspectRatio: 1,
            children: cells,
          ),
          const Divider(color: AppPalette.borderLight),
          Row(
            children: [
              const Icon(
                Icons.circle,
                color: AppPalette.primaryGreen,
                size: 9,
              ),
              const SizedBox(width: 6),
              Text(
                DateFormat('d MMMM yyyy').format(selected),
                style: const TextStyle(
                  fontSize: 10,
                  color: AppPalette.textMuted,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// SCHEDULE
// -----------------------------------------------------------------------------

class _SchedulePanel extends StatelessWidget {
  const _SchedulePanel({
    required this.hearings,
    required this.upcoming,
  });

  final List<CaseModel> hearings;
  final List<CaseModel> upcoming;

  @override
  Widget build(BuildContext context) {
    final items = hearings.isNotEmpty ? hearings : upcoming.take(4).toList();

    return _Panel(
      title: "Today's Schedule",
      subtitle: hearings.isEmpty
          ? 'Your upcoming hearings'
          : 'Your hearings and appointments for today',
      icon: Icons.calendar_month_outlined,
      action: 'View Calendar',
      onAction: () => Navigator.of(context).pushNamed('/calendar'),
      child: items.isEmpty
          ? const _EmptyPanel(
              icon: Icons.event_available_outlined,
              title: 'No hearings scheduled',
              message: 'Your schedule is clear.',
            )
          : Column(
              children: [
                for (final item in items.take(4))
                  _ScheduleRow(
                    item: item,
                    showHearing: hearings.isNotEmpty,
                  ),
              ],
            ),
    );
  }
}

class _ScheduleRow extends StatelessWidget {
  const _ScheduleRow({
    required this.item,
    required this.showHearing,
  });

  final CaseModel item;
  final bool showHearing;

  @override
  Widget build(BuildContext context) {
    final date = item.nextHearingDate!;

    return Container(
      padding: const EdgeInsets.symmetric(vertical: 11),
      decoration: const BoxDecoration(
        border: Border(
          bottom: BorderSide(color: AppPalette.borderLight),
        ),
      ),
      child: Row(
        children: [
          Container(
            width: 8,
            height: 8,
            decoration: const BoxDecoration(
              color: AppPalette.statusSuccess,
              shape: BoxShape.circle,
            ),
          ),
          const SizedBox(width: 12),
          SizedBox(
            width: 72,
            child: Text(
              DateFormat('hh:mm a').format(date),
              style: const TextStyle(
                fontSize: 11,
                fontWeight: FontWeight.w700,
              ),
            ),
          ),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  item.caseTitle,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  '${item.caseNumber} · ${item.courtName}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontSize: 10,
                    color: AppPalette.textMuted,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          if (!showHearing)
            Text(
              DateFormat('d MMM').format(date),
              style: const TextStyle(
                fontSize: 10,
                color: AppPalette.textMuted,
              ),
            )
          else
            const _StatusLabel('Hearing'),
        ],
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// WORKSPACE
// -----------------------------------------------------------------------------

class _WorkspacePanel extends StatelessWidget {
  const _WorkspacePanel({
    required this.active,
    required this.hearings,
    required this.reminders,
  });

  final int active;
  final int hearings;
  final int reminders;

  @override
  Widget build(BuildContext context) {
    return _Panel(
      title: 'Your Workspace',
      subtitle: 'Your customized workspace for quick access',
      icon: Icons.grid_view_rounded,
      child: Column(
        children: [
          Row(
            children: [
              Expanded(
                child: _WorkspaceMetric(
                  title: 'Cases',
                  value: '$active',
                  icon: Icons.folder_outlined,
                  onTap: () => Navigator.of(context).pushNamed('/cases'),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: _WorkspaceMetric(
                  title: 'Hearings',
                  value: '$hearings',
                  icon: Icons.calendar_month_outlined,
                  onTap: () => Navigator.of(context).pushNamed('/calendar'),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: _WorkspaceMetric(
                  title: 'Reminders',
                  value: '$reminders',
                  icon: Icons.notifications_none_rounded,
                  onTap: () => Navigator.of(context).pushNamed('/reminders'),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          ClipRRect(
            borderRadius: BorderRadius.circular(8),
            child: SizedBox(
              height: 115,
              width: double.infinity,
              child: Stack(
                fit: StackFit.expand,
                children: [
                  Image.asset(
                    'assets/images/led_stay_focused.png',
                    fit: BoxFit.cover,
                    errorBuilder: (_, _, _) => Container(
                      color: AppPalette.primaryGreen,
                    ),
                  ),
                  Container(
                    decoration: BoxDecoration(
                      color: Colors.black.withValues(alpha: 0.45),
                    ),
                  ),
                  const Positioned(
                    left: 15,
                    bottom: 13,
                    child: Text(
                      'Stay focused. Stay prepared.',
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 15,
                        fontStyle: FontStyle.italic,
                        fontFamily: 'Georgia',
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _WorkspaceMetric extends StatelessWidget {
  const _WorkspaceMetric({
    required this.title,
    required this.value,
    required this.icon,
    required this.onTap,
  });

  final String title;
  final String value;
  final IconData icon;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(9),
      child: Container(
        padding: const EdgeInsets.symmetric(
          vertical: 13,
          horizontal: 5,
        ),
        decoration: BoxDecoration(
          border: Border.all(color: AppPalette.borderLight),
          borderRadius: BorderRadius.circular(9),
        ),
        child: Column(
          children: [
            Icon(
              icon,
              color: AppPalette.primaryGreen,
              size: 22,
            ),
            const SizedBox(height: 6),
            Text(
              title,
              style: const TextStyle(fontSize: 10),
            ),
            const SizedBox(height: 4),
            Text(
              value,
              style: const TextStyle(
                fontSize: 17,
                fontWeight: FontWeight.w800,
                color: AppPalette.primaryGreen,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// REMINDERS
// -----------------------------------------------------------------------------

class _RemindersPanel extends StatelessWidget {
  const _RemindersPanel({
    required this.reminders,
    required this.loading,
    required this.error,
  });

  final List<ReminderModel> reminders;
  final bool loading;
  final bool error;

  @override
  Widget build(BuildContext context) {
    return _Panel(
      title: 'Reminders',
      subtitle: 'Important tasks and deadlines',
      icon: Icons.notifications_none_rounded,
      action: 'View all',
      onAction: () => Navigator.of(context).pushNamed('/reminders'),
      child: error
          ? const WindowsMessageState(
              icon: Icons.cloud_off_outlined,
              title: 'Reminders unavailable',
              message: 'Check your connection or permissions.',
              isError: true,
            )
          : loading && reminders.isEmpty
              ? const WindowsLoadingPanel()
              : reminders.isEmpty
                  ? const _EmptyPanel(
                      icon: Icons.task_alt_rounded,
                      title: "You're all caught up",
                      message: 'No pending reminders.',
                    )
                  : Column(
                      children: [
                        for (final reminder in reminders.take(4))
                          _ReminderRow(reminder: reminder),
                      ],
                    ),
    );
  }
}

class _ReminderRow extends StatelessWidget {
  const _ReminderRow({required this.reminder});

  final ReminderModel reminder;

  @override
  Widget build(BuildContext context) {
    final overdue = reminder.isOverdue;

    return InkWell(
      onTap: () => Navigator.of(context).pushNamed('/reminders'),
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 11),
        decoration: const BoxDecoration(
          border: Border(
            bottom: BorderSide(color: AppPalette.borderLight),
          ),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: 9,
              height: 9,
              margin: const EdgeInsets.only(top: 4),
              decoration: BoxDecoration(
                color: overdue
                    ? AppPalette.statusDanger
                    : AppPalette.accentGold,
                shape: BoxShape.circle,
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    reminder.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 5),
                  Text(
                    '${DateFormat('d MMM').format(reminder.dueDateTime)}'
                    ' · ${reminder.caseTitle ?? 'General'}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontSize: 10,
                      color: AppPalette.textMuted,
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// BOTTOM STATISTICS
// -----------------------------------------------------------------------------

class _StatisticsStrip extends StatelessWidget {
  const _StatisticsStrip({
    required this.active,
    required this.hearings,
    required this.urgent,
    required this.starred,
  });

  final int active;
  final int hearings;
  final int urgent;
  final int starred;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: 14,
        vertical: 15,
      ),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        border: Border.all(color: AppPalette.borderLight),
        borderRadius: BorderRadius.circular(11),
      ),
      child: LayoutBuilder(
        builder: (context, constraints) {
          final width = (constraints.maxWidth - 36).clamp(0.0, double.infinity) / 4;

          final stats = [
            ('Active Matters', active, Icons.folder_outlined),
            ('Upcoming Hearings', hearings, Icons.event_outlined),
            ('Urgent Matters', urgent, Icons.warning_amber_rounded),
            ('Starred Cases', starred, Icons.star_outline_rounded),
          ];

          return Wrap(
            spacing: 12,
            runSpacing: 12,
            children: [
              for (int i = 0; i < stats.length; i++)
                SizedBox(
                  width: width,
                  child: Row(
                    children: [
                      Container(
                        width: 39,
                        height: 39,
                        decoration: const BoxDecoration(
                          color: Color(0xFFF0E8D8),
                          shape: BoxShape.circle,
                        ),
                        child: Icon(
                          stats[i].$3,
                          color: AppPalette.primaryGreen,
                          size: 20,
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              stats[i].$1,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                color: AppPalette.textMuted,
                                fontSize: 10,
                              ),
                            ),
                            const SizedBox(height: 3),
                            Text(
                              '${stats[i].$2}',
                              style: const TextStyle(
                                color: AppPalette.textPrimary,
                                fontSize: 20,
                                fontWeight: FontWeight.w800,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
            ],
          );
        },
      ),
    );
  }
}

// -----------------------------------------------------------------------------
// SHARED PRESENTATION
// -----------------------------------------------------------------------------

class _Panel extends StatelessWidget {
  const _Panel({
    required this.title,
    required this.icon,
    required this.child,
    this.subtitle,
    this.action,
    this.onAction,
  });

  final String title;
  final String? subtitle;
  final IconData icon;
  final Widget child;
  final String? action;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.fromLTRB(14, 14, 14, 12),
      decoration: BoxDecoration(
        color: AppPalette.cardBackground,
        border: Border.all(color: AppPalette.borderLight),
        borderRadius: BorderRadius.circular(11),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                icon,
                size: 22,
                color: AppPalette.primaryGreen,
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      title,
                      style: TextStyle(
                        fontFamily: AppTypography.heading,
                        fontSize: 17,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    if (subtitle != null)
                      Text(
                        subtitle!,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 10,
                          color: AppPalette.textMuted,
                        ),
                      ),
                  ],
                ),
              ),
              if (action != null)
                TextButton(
                  onPressed: onAction,
                  style: TextButton.styleFrom(
                    foregroundColor: AppPalette.primaryGreen,
                    padding: const EdgeInsets.symmetric(horizontal: 5),
                    minimumSize: const Size(0, 30),
                  ),
                  child: Text(
                    action!,
                    style: const TextStyle(fontSize: 10),
                  ),
                ),
            ],
          ),
          const Divider(color: AppPalette.borderLight, height: 22),
          child,
        ],
      ),
    );
  }
}

class _EmptyPanel extends StatelessWidget {
  const _EmptyPanel({
    required this.icon,
    required this.title,
    required this.message,
  });

  final IconData icon;
  final String title;
  final String message;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 18),
      child: Center(
        child: Column(
          children: [
            Icon(
              icon,
              size: 27,
              color: AppPalette.textMuted,
            ),
            const SizedBox(height: 8),
            Text(
              title,
              style: const TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 4),
            Text(
              message,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: AppPalette.textMuted,
                fontSize: 10,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _StatusLabel extends StatelessWidget {
  const _StatusLabel(this.label);

  final String label;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: 9,
        vertical: 5,
      ),
      decoration: BoxDecoration(
        color: const Color(0xFFE4EFE5),
        borderRadius: BorderRadius.circular(20),
      ),
      child: Text(
        label,
        style: const TextStyle(
          color: AppPalette.primaryGreen,
          fontSize: 10,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }
}

class _CompactError extends StatelessWidget {
  const _CompactError({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 9),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: AppPalette.errorFill,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: AppPalette.noteBorder),
      ),
      child: Row(
        children: [
          const Icon(
            Icons.info_outline,
            size: 16,
            color: AppPalette.statusDanger,
          ),
          const SizedBox(width: 9),
          Expanded(
            child: Text(
              message,
              style: const TextStyle(
                fontSize: 10,
                color: AppPalette.statusDangerDark,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
